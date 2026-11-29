<p align="center">
  <img src="docs/banner.webp" alt="obsidian-rag: local hybrid search over an Obsidian vault" width="880">
</p>

# obsidian-rag

[![CI](https://github.com/kastormdz/obsidian-rag/actions/workflows/ci.yml/badge.svg)](https://github.com/kastormdz/obsidian-rag/actions/workflows/ci.yml)

Search and edit an [Obsidian](https://obsidian.md) vault from the terminal, with a single
binary: `obsn`. It reads the notes from disk and builds a local SQLite index with embeddings.
No server and no account: the index is a file. The vault stays as markdown on your disk.

[Versión en español](README.es.md)

## Install

```bash
git clone https://github.com/kastormdz/obsidian-rag.git
cd obsidian-rag
python -m venv .venv && . .venv/bin/activate   # Python 3.11+
pip install -e .
```

The first search downloads the model (241 MB) into `~/.cache/fastembed`. Loading it costs
1.5 s, and it only happens when the query cannot be resolved lexically.

## Point it at your vault

By default it looks for the vault in `~/Obsidian`. If yours is there, you are done.

If it lives somewhere else, point `OBS_RAG_VAULT` at the folder that contains `.obsidian/`,
which is the vault root. It is not a subfolder and not the vault name: it is the directory.

```bash
export OBS_RAG_VAULT="$HOME/Documents/my-vault"                     # this session
echo 'export OBS_RAG_VAULT="$HOME/Documents/my-vault"' >> ~/.bashrc # permanent
```

To check it took, `obsn status` prints the vault and the index it is using:

```
$ obsn status
vault=/home/you/Documents/my-vault
index=/home/you/.local/share/obsidian-rag/index.db
```

Three things that cost people an afternoon:

- The index belongs to one vault. Index paths are relative to the vault root. If you
  change `OBS_RAG_VAULT`, the old index still points at notes that no longer exist: run
  `obsn reindex`, which purges the leftovers and indexes the new ones. It will take as long as
  embedding a whole vault, because to the index every note is new.
- One vault, one index. For two vaults, give each one its own file:
  `OBS_RAG_VAULT=~/other OBS_RAG_INDEX=~/.local/share/obsidian-rag/other.db obsn reindex`.
- A wrong path will not empty your index. `reindex` refuses when the vault does not exist,
  or when it has no notes while the index does: it tells you to check `OBS_RAG_VAULT` instead
  of purging 200 notes over a typo. To empty it on purpose, `obsn reindex --force`.

If the reindex runs from systemd, the service does not inherit your shell: put the variable
in the unit.

```ini
[Service]
Environment=OBS_RAG_VAULT=/home/you/Documents/my-vault
```

## Commands

Search:

```bash
obsn rag "wildcard certificates"    # hybrid: lexical + semantic
obsn rag "backup" 10 --json         # result count and JSON output
obsn search certificates            # substring over the content, no model
obsn status                         # notes, chunks, vectors, model
obsn reindex                        # incremental: only what changed
obsn reindex --force                # everything again
```

Files:

```bash
obsn read  "02-docs/note.md"
obsn write "02-docs/new.md" --file ~/tmp/note.md
obsn edit  "02-docs/note.md" append --file ~/tmp/tail.md
obsn delete "02-docs/old.md"        # to .trash; --hard really deletes
obsn move  "02-docs/a.md" "02-docs/b.md"
obsn list  "02-docs" --limit 20
obsn folders
obsn tags
obsn meta  "02-docs/note.md"        # frontmatter, tags, backlinks
```

Graph:

```bash
obsn graph --stats                  # one-line summary
obsn graph --orphans                # notes with no incoming links
obsn graph --clusters               # islands and components
obsn graph --broken                 # wikilinks that resolve to nothing
obsn link --neighbors docker        # notes close to a topic
obsn link --propose                 # proposes new links, writes nothing
obsn link --apply                   # writes them into the notes
obsn link --apply --exclude Privado/Claves   # ...but never that folder
```

`link --apply` modifies your notes. Run `--propose` first. It never reads or writes the
folders in `OBS_RAG_LINK_EXCLUDE` (or `--exclude`, repeatable): the built-in list is
`03-Personal/Secrets`, `06-Todo`, `05-Archive` and `.obsidian`, because those were the
sensitive folders of the vault this tool was written on. **Add yours** — the guarantee only
covers names it knows.

The MCP standard names (`read_note`, `write_note`, `search_notes`, `list_tags` and the rest)
work as aliases, so an agent does not have to translate anything.

## How search works

`rag` blends two signals into a single score:

```
0.6 · tf·idf  +  0.4 · cosine  +  0.35 · coverage
```

Coverage is measured per note, not per chunk. If your query names things that live in
different sections of the same note, that note moves up as a whole. Terms that appear in the
path or the heading get a boost, because a chunk that only says "First deploy" says nothing
on its own.

Before touching a vector, the search tries to answer from the inverted index. Almost every
real query names something that is written in some note, and in that case there is no need to
pull 11 MB of vectors or import numpy: 70 ms end to end versus 1.5 s when the model has to
load.

When none of the query words appear in the fragment, the cosine has to reach 0.62 or the
result is dropped. An empty list beats an invented answer.

`search` is a different tool: substring over the text, no model. Use it when you know the
exact word and want speed.

## Freshness

An index that is up to date can still return a note that stopped being true six months ago.
The index freshness is solved already (content hash plus the timer in `contrib/systemd/`);
this is the other half:
a note can declare when it expires.

```yaml
---
stale_after: 2026-12-31   # a date, or a full ISO instant with offset
updated: 2026-10-01       # optional, informational: when it was last reviewed
---
```

The rules are deliberately small:

| | |
|---|---|
| Semantics | stale when `now >= stale_after`; a date without a time means the end of that day, local |
| No date | the note is `undated`: it is not penalised and not filtered. Punishing the absence would turn "I don't know" into "it's false" |
| Ranking | a stale note's score is multiplied by `OBS_RAG_STALE_PENALTY` (default `0.75`). It slides down, it does not disappear |
| Hard filter | only with `--fresh-only` (`fresh_only` in the plugin). Dropping stale notes by default would return "not found", which is the same lie in the other direction |

```bash
obsn rag "certificados" --fresh-only     # only notes that are still true
obsn stale                               # what expired, and how long ago
obsn stale --days 90 --json              # the worst offenders, machine-readable
obsn status                              # adds stale / undated to the line
obsn meta 02-infra/dns.md                # "freshness: STALE, 76 days ago"
```

The field name and its semantics are the ones from [OKF v0.2 §5.5](https://github.com/GoogleCloudPlatform/knowledge-catalog/blob/main/okf/SPEC.md):
a note that declares `stale_after` is already portable to a bundle, and a consumer that
understands OKF reads this one without translation.

## The embedding model

`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`. fastembed serves it as a
quantized ONNX build (`qdrant/paraphrase-multilingual-MiniLM-L12-v2-onnx-Q`), 241 MB in
`~/.cache/fastembed`.

| | |
|---|---|
| Dimensions | 384 (`float32`, 1,536 B per chunk) |
| Layers | 12 |
| Languages | multilingual, trained on Spanish and English among others |
| Runtime | ONNX Runtime on CPU, no torch |
| On disk | 241 MB (224 graph + 16 tokenizer) |
| Loading it | ~1.5 s, and only when the query is not resolved lexically |
| Embedding | ~38 chunks/s on this CPU, so a full vault takes a few minutes |
| Cost in the index | ~1.5 KB per chunk, almost all of it the 384-float vector |

### Why this one

1. It understands Spanish. The vault is in Spanish with English technical terms. An
   English-only model loses exactly the paraphrases a RAG has to handle.
2. It runs on CPU, no GPU. Quantized ONNX and 12 layers: 1.5 s to load and a few minutes to
   embed a whole vault. A bigger model multiplies that cost without touching the real problem.
3. 384 dimensions are enough. Each vector is 1,536 B and grows linearly with the chunk count.
   At 768 that part of the index doubles and search gets slower, without improving the queries
   that matter.
4. The ceiling is the ranking, not the model. With a paraphrase that shares no words, top-1
   hits 4 out of 10; when the query carries the exact term, 4 out of 5. That is why precision
   comes from IDF coverage and the cosine is only one part of the score.
5. A bigger model did not fit. `paraphrase-multilingual-mpnet-base-v2` (1.1 GB, 768 dims) died
   out of memory (SIGKILL) before finishing the benchmark on this machine, so it stayed out.

To try another model without touching the index:

```bash
python bench/compare_models.py sentence-transformers/paraphrase-multilingual-mpnet-base-v2
```

It measures against the chunks already indexed: top-1 and top-5 on the paraphrases, plus the
highest cosine among out-of-domain queries. To adopt it, `OBS_RAG_MODEL=<model> obsn reindex
--force`: the index stores the model in `meta` and rebuilds itself, and the vector cache key
includes the model, so nothing stale is reused.

## The index

It is built from a content hash. A `touch` does not fool it, and neither does an edit that
keeps the same length. `reindex` without `--force` only touches what changed, and takes 0.1 s
when nothing did.

Chunks follow blocks: a whole table or a whole list is one chunk. It used to be one row per
chunk, and with one-line micro-chunks the ranking favored table rows over the sections that
explain the topic. The same vault came down to under half the chunks.

The index does not store the note text. It stores terms, a line range per chunk and the
vector. When a result is printed, those lines are re-read from the vault. That is ~1.5 KB of
vector per chunk plus the inverted index: 200 notes with 10,000 chunks land around 70 MB, and
it is not a readable copy of the vault.

Vectors are cached by a hash of the text plus the model. That is why `reindex --force` with a
warm cache takes 7 s instead of 198.

`obsn status` reports when the index was built (`indexed_at` in ISO, `age_min` in
minutes) and how many notes it sees. That is what separates a fresh index from a three-day-old
one when a search misses something it should find. It also reports `embedder` and
`vectors_missing`: an index built while fastembed was missing keeps working lexically, and
`status` says so instead of pretending the semantic half is there. The next `reindex` fills
the missing vectors by itself.

## Alongside ovaultd

This is not a sync tool. If you want the vault on several machines and a server that cannot
read it, that is a different project: [ovaultd](https://github.com/kastormdz/ovaultd), a
self-hosted sync server that stores encrypted blobs and knows neither the content nor the
paths.

They complement each other, and neither needs the other:

| | ovaultd | obsidian-rag |
|---|---|---|
| What it solves | getting the vault onto all your machines without the server reading it | finding and editing notes on the machine you are on |
| Where the data lives | encrypted blobs on your server | plaintext markdown on your disk |
| What the index sees | nothing, it does not read blobs | the local text |

That split is exactly why it works: ovaultd never holds the plaintext, so the index cannot be
fed from the server. It indexes the vault on the machine running `obsn`. When ovaultd writes a
change to disk, the next `reindex` picks it up; when you write through `obsn`, the background
worker handles it.

Neither one will ask you to install the other.

## Background reindex

`write`, `edit`, `delete` and `move` trigger a separate reindex: `fork+exec`, a 1.5 s wait to
group bursts, and a `flock` so two runs cannot step on each other. The command gives you the
prompt back in about 60 ms. A write that lands while the build is running leaves a marker, so
the worker does one more pass instead of losing it.

For changes made by another process (your editor, a sync) install the timer that ships in
`contrib/systemd/`. It is a user unit, no root, and a no-op build costs ~0.1 s:

```bash
mkdir -p ~/.config/systemd/user
cp contrib/systemd/obsn-reindex.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now obsn-reindex.timer
```

Edit `OBS_RAG_VAULT` in `obsn-reindex.service` first if your vault is not `~/Obsidian` (a
systemd unit does not inherit your shell).

Turn it off with `OBS_RAG_NO_ASYNC=1`.

## Configuration

| Variable | Default | What it does |
|---|---|---|
| `OBS_RAG_VAULT` | `~/Obsidian` | vault to read and index (see [Point it at your vault](#point-it-at-your-vault)) |
| `OBS_RAG_INDEX` | `$XDG_DATA_HOME/obsidian-rag/index.db` | index file |
| `OBS_RAG_CACHE` | `$XDG_CACHE_HOME/fastembed` | model cache |
| `OBS_RAG_MODEL` | `paraphrase-multilingual-MiniLM-L12-v2` | embedding model (see [The embedding model](#the-embedding-model)) |
| `OBS_RAG_NO_ASYNC` | unset | `1` disables the background reindex |
| `OBS_RAG_LINK_EXCLUDE` | built-in list | folders `link --apply` never touches, `:`-separated (see [Commands](#commands)) |

## Upgrade

```bash
obsn upgrade --check   # 0 up to date · 10 update available · 1 error
obsn upgrade           # fetch + fast-forward, reinstalls if pyproject.toml changed, reindexes
obsn upgrade --how     # what it does, step by step
```

It refuses to run on a dirty tree and never creates a merge commit. If the install is not
editable (no `.git` next to the package), it points you at `pip install -U`.

## Versions

The package follows SemVer. The history is in [CHANGELOG.md](CHANGELOG.md), Keep a Changelog
format. While we are on 0.x, a change to the index schema or the ranking bumps the minor,
because it forces a rebuild; a fix bumps the patch.

```bash
obsn --version          # e.g. 0.4.0
obsn upgrade --check    # 0 up to date · 10 update available · 1 error
```

`--check` looks at new commits and at the last published tag, so a loose commit does not count
as a version.

Releases are cut with `scripts/release.sh`:

```bash
scripts/release.sh --check      # validates clean main, the gate and what would ship
scripts/release.sh 0.4.1        # bump, changelog, tag, push and GitHub release
```

It runs the full gate before touching anything, moves whatever is under `[Unreleased]` into the
new version with today's date, creates the annotated tag and the release, and reinstalls the
editable package so `obsn --version` reflects it. If `[Unreleased]` is empty it refuses: there
is nothing to ship.

## Hermes plugin

`plugins/obsidian-rag/` turns the vault into seven tools the agent calls on its own:
`vault_search`, `vault_read`, `vault_write`, `vault_list`, `vault_move`, `vault_delete` and
`vault_status`. It also bundles a skill (`obsidian-rag:vault`) with the right order: search
before answering, read before quoting, look for the canonical note before creating a new one.

```bash
hermes plugins install kastormdz/obsidian-rag#plugins/obsidian-rag --no-enable
hermes plugins enable obsidian-rag
```

The plugin does not import the engine: every call runs `obsn` in a subprocess (73 ms
measured, 24 of them interpreter startup). That keeps numpy and the 241 MB model out of the
gateway process, a broken search cannot take the agent down, and the CLI stays the single
API. Configuration lives in `plugins.entries.obsidian-rag`: `obsn`, `vault` and `timeout`.

## Hermes memory provider (`plugins/obsidian-rag-prefetch/`)

The tools plugin above makes the agent search **on demand**. `plugins/obsidian-rag-prefetch/` goes one step
further: a Hermes `MemoryProvider` that injects the semantically most relevant notes **into every
turn automatically** — the agent answers with the right note already in context, no tool call, no
retrieval round-trip.

It runs `obsn rag` (same subprocess pattern as the tools plugin) over one or more indexed vaults,
merges the hits by score, and injects the top block (~450 tokens) as the recall for the turn. It
runs alongside built-in memory — MEMORY.md / USER.md keep working untouched — and is strictly
read-only.

```yaml
memory:
  provider: obsidian-rag-prefetch
  obsidian-rag-prefetch:
    vaults:
      - name: notes
        vault: /path/to/vault
        index: /path/to/index.db
      - name: brain
        vault: /path/to/other
        index: /path/to/other.db
```

Build the index first (`OBS_RAG_VAULT=<vault> OBS_RAG_INDEX=<index> obsn reindex --force`),
restart Hermes, done. Tuning via `memory.obsidian-rag-prefetch.min_score` (0.28) and `max_hits` (4).
Quick single-vault start: set `OBS_RAG_VAULT` + `OBS_RAG_INDEX` in the environment instead of
the config block. Full setup notes in `plugins/obsidian-rag-prefetch/__init__.py` docstring.

## Proveedor de memoria de Hermes (`plugins/obsidian-rag-prefetch/`) — español

### La idea clave: prefetch en lugar de búsqueda

| | Plugin de herramientas (`obsidian-rag`) | Proveedor de memoria (`obsidian-rag-prefetch`) |
|---|---|---|
| ¿Quién busca? | El agente — cuando se le ocurre | Hermes — **automáticamente en cada mensaje** |
| ¿Cuándo? | Solo si el usuario lo pide en el chat | Antes de que empiece la respuesta |
| Resultado | El agente llama a `vault_search` (1.500–3.000 tokens extra, 5–15 s de espera) | Los resultados **ya están en el contexto** (~450 tokens) |

La palabra clave es **prefetch**: en cada turno Hermes llama a `prefetch(<mensaje>)`. El proveedor
extrae los términos de búsqueda (forma base, máx. 8 palabras), ejecuta una vez `obsn rag` por cada
vault (en local, por CPU, cero tokens de API), mezcla los resultados de todos los vaults por puntuación
e inyecta los mejores como bloque de recall en ese turno. Así la respuesta del agente se basa
directamente en la nota correcta — sin comando de búsqueda. Además, `queue_prefetch` se ejecuta en un
hilo en segundo plano, de modo que el resultado ya está listo cuando el agente lo necesita.

### Configuración (3 pasos)

```bash
# 1) Construir el índice (una vez por vault; repetir tras cambios grandes)
OBS_RAG_VAULT=/ruta/al/vault OBS_RAG_INDEX=~/.local/share/obsidian-rag/index-notas.db obsn reindex --force
```

```yaml
# 2) config.yaml — funciona JUNTO con la memoria integrada (MEMORY.md/USER.md siguen activos)
memory:
  provider: obsidian-rag-prefetch
  obsidian-rag-prefetch:
    min_score: 0.28   # umbral: por debajo no se inyecta nada
    max_hits: 4       # máx. resultados por turno (mezclados entre todos los vaults)
    vaults:
      - name: notas
        vault: /ruta/al/vault
        index: ~/.local/share/obsidian-rag/index-notas.db
      - name: brain                  # tantos vaults como quieras
        vault: /ruta/al/otro
        index: ~/.local/share/obsidian-rag/index-brain.db
```

```bash
# 3) Reiniciar Hermes. El bloque inyectado tiene este aspecto:
#
# Obsidian vault notes (obsidian-rag-prefetch) — relevant to this message:
# - [notas] Tasks/Einkaufsliste für Gabi.md · 🛒 Einkaufsliste für Gabi (score 0.55)
```

### Ajustes

- **`min_score` más alto** (p. ej. 0.4) si se inyecta demasiado relleno; más bajo si faltan
  resultados relevantes. `max_hits` limita el presupuesto de tokens.
- **Filtro de ruido integrado:** mensajes de menos de 3 caracteres, números puros y resultados
  por debajo del umbral se descartan — nada de balastro con «ok» o «gracias».
- **Solo lectura:** el proveedor nunca escribe en el vault y no ofrece herramientas.
- **Inicio rápido sin config.yaml:** basta con definir `OBS_RAG_VAULT` + `OBS_RAG_INDEX` en el
  entorno (p. ej. en `~/.profile`).
- **¿Falta un vault o un índice?** Se omite silenciosamente; el resto sigue funcionando.


## Hermes Memory-Provider (`plugins/obsidian-rag-prefetch/`) — deutsche Anleitung

### Der Kern: Prefetch statt Suche

Beide Ansätze unterscheiden sich in **wer** die Notiz findet:

| | Tools-Plugin (`obsidian-rag`) | Memory-Provider (`obsidian-rag-prefetch`) |
|---|---|---|
| Wer sucht | Der Agent — wenn er daran denkt | Hermes — **bei jeder Nachricht, automatisch** |
| Wann | Nur auf Wunsch im Chat | Bevor die Antwort überhaupt beginnt |
| Ergebnis | Der Agent ruft `vault_search` auf (1.500–3.000 Tokens Extra, 5–15 s Wartezeit) | Die Treffer stehen **schon im Kontext** (~450 Tokens) |

Das Zauberwort heißt **Prefetch**: Hermes ruft bei jedem Turn `prefetch(<Nachricht>)` auf.
Der Provider extrahiert die Suchbegriffe (Grundform, max. 8 Wörter), führt pro Vault einmal
`obsn rag` aus (lokal, CPU, null API-Tokens), mischt die Treffer aller Vaults nach Score
und injiziert die Besten als Recall-Block in diesen Turn. Die Antwort des Agents basiert dann
direkt auf der passenden Notiz — ganz ohne Suchkommando.

Nebenbei: `queue_prefetch` läuft im Hintergrund-Thread, das Ergebnis liegt bereit, wenn der
Agent es braucht.

### Setup (3 Schritte)

```bash
# 1) Index bauen (einmal pro Vault; nach größeren Änderungen wiederholen)
OBS_RAG_VAULT=/pfad/zum/vault OBS_RAG_INDEX=~/.local/share/obsidian-rag/index-notes.db obsn reindex --force
```

```yaml
# 2) config.yaml — läuft NEBEN dem builtin-Memory (MEMORY.md/USER.md bleiben aktiv!)
memory:
  provider: obsidian-rag-prefetch
  obsidian-rag-prefetch:
    min_score: 0.28   # Schwelle: darunter wird nichts injiziert
    max_hits: 4       # max. Treffer pro Turn (über alle Vaults gemischt)
    vaults:
      - name: notizen               # Label im injizierten Block
        vault: /pfad/zum/vault
        index: ~/.local/share/obsidian-rag/index-notes.db
      - name: brain                 # beliebig viele weitere Vaults
        vault: /pfad/zum/anderen
        index: ~/.local/share/obsidian-rag/index-brain.db
```

```bash
# 3) Neustart — fertig. Der Injektionsblock sieht dann so aus:
#
# Obsidian vault notes (obsidian-rag-prefetch) — relevant to this message:
# - [notizen] Tasks/Einkaufsliste für Gabi.md · 🛒 Einkaufsliste für Gabi (score 0.55)
# - [brain] Memories/Homelab-Infrastruktur.md · mac-mini … (score 0.31)
```

### Tuning & Feinheiten

- **`min_score` hochdrehen** (z. B. 0.4), wenn zu viel Halbgares injiziert wird; runter, wenn
  relevante Treffer fehlen. `max_hits` begrenzt das Token-Budget.
- **Rauschfilter eingebaut:** Nachrichten unter 3 Zeichen, reine Zahlen und Treffer unterhalb
  der Schwelle werden verworfen — kein Ballast bei „ok" oder „danke".
- **Read-only:** Der Provider schreibt nie ins Vault und stellt keine Tools bereit.
- **Schnellstart ohne config.yaml:** Nur `OBS_RAG_VAULT` + `OBS_RAG_INDEX` in die Umgebung
  setzen (z. B. in `~/.profile`), Rest optional.
- **Fehlt ein Vault-Verzeichnis/Index?** Wird still übersprungen, der Rest bleibt aktiv.



The only tool that asks before acting is `vault_delete` with `permanent: true`: it deletes
without the trash, so the plugin gates it with a hook and the user sees the path. Everything
else writes atomically or goes to `.trash`.

## For agents

`skills/obsidian-rag/SKILL.md` is a skill with YAML frontmatter and a protocol: when to use
`rag` and when `search`, what to do when the result is empty, how to cite the note, and the
argv pitfalls. Point the agent there instead of explaining the tool. With the Hermes plugin
installed, the skill ships with it and there is nothing to copy.

## Security

- Every path is resolved and checked to stay inside the vault. `../..`, absolute paths and
  symlinks pointing outside are rejected.
- Writes are atomic: temp file, `fsync`, `rename`.
- `delete` moves the note to `.trash/` with a timestamp and its original folder. Only `--hard`
  really deletes.
- The index does not store the text, but it does store the full vocabulary and the vectors.
  Treat it as sensitive data, with the same care as the vault.
- **What an agent can do with the plugin**: `vault_write`, `vault_move` and `vault_delete` act
  without a prompt; only a permanent delete asks, through a `pre_tool_call` hook. The plugin
  runs the separately installed `obsn` from `PATH` (it does not install or pin it), and `obsn`
  downloads the embedding model (~241 MB) on the first index.

## Tests

```bash
python -m unittest discover -s tests -t .
```

The whole suite runs against temporary vaults: it never touches a real one. There are more
than 130 today, and the exact number is printed by the command itself. CI runs it with
`-W error::ResourceWarning`, so an unclosed SQLite connection is a failure.

The CLI has its own E2E (async reindex, delete/move, `--json` contract, exit codes), and the
Hermes plugin loads the way Hermes does and exercises all seven tools:

```bash
python tests/e2e_cli.py       # 32 checks
python tests/e2e_plugin.py    # 38 checks
hermes plugins doctor plugins/obsidian-rag --ci
```

To measure retrieval and latency before changing the ranking, the chunker or the model:

```bash
python bench/bench_search.py --verbose
python bench/bench_search.py --fixture --verbose   # versioned corpus, no vault needed
python bench/bench_vigencia.py
python bench/compare_models.py
```

`--fixture` is what `bench/gate.sh` uses: it builds a temporary vault from `bench/fixture/`
and runs the same cases, so the gate works on a clean machine and in CI. `BENCH_REAL=1 bash
bench/gate.sh` measures your real index instead.

Reference numbers on the author's vault: paraphrases hit top-1 in 4 of 10 cases, top-5 in 5
of 10, zero false positives across 8 out-of-domain queries, and top-5 5/5 when the term is
exact (4/5 on top-1). Pure semantic retrieval is the weak spot: a 384-dimension, 12-layer
model on CPU does not handle a paraphrase with no shared words well. If that matters more to
you than speed, `bench/compare_models.py` compares alternatives against the index you already
have.

## License

MIT.
