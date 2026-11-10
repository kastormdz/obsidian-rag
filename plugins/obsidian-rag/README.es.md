# Plugin de Hermes para obsidian-rag

Siete tools para que un agente de Hermes busque, lea y escriba en el vault, con `obsn`
como motor. Sin dependencias de Python: el plugin es un adaptador sobre el binario.

```
plugins/obsidian-rag/
├── plugin.yaml      # manifiesto (tools, config, versión)
├── __init__.py      # register(ctx)
├── schemas.py       # lo que ve el modelo
├── tools.py         # handlers
├── client.py        # subprocess → obsn
└── skills/vault/SKILL.md   # cuándo usar cada tool (se carga como obsidian-rag:vault)
```

## Los tools

| Tool | Qué hace | Motor |
|---|---|---|
| `vault_search` | Búsqueda híbrida (`hybrid`) o substring (`exact`), con folder/tag; devuelve `stale` por hit y acepta `fresh_only` | `obsn rag` · `obsn search` |
| `vault_read` | Lee una nota entera | `obsn read` |
| `vault_write` | Crea, agrega, prepende o reemplaza texto | `obsn write` · `obsn edit` |
| `vault_list` | Notas, carpetas con conteo o tags con uso | `obsn list` · `folders` · `tags` |
| `vault_move` | Mueve o renombra; no pisa el destino | `obsn move` |
| `vault_delete` | A la papelera, o permanente con `permanent: true` (**pide aprobación**) | `obsn delete` |
| `vault_status` | Vault activo, notas, chunks, modelo, vencidas | `obsn status` |

El único tool irreversible es `vault_delete` con `permanent: true`. Un hook `pre_tool_call`
devuelve `{"action": "approve", ...}` con `rule_key: vault_delete_permanent`, así que el
usuario ve el path antes de que se borre algo sin vuelta. El borrado normal va a `.trash` y
no pregunta.

## Qué puede tocar el agente

Dicho explícito, porque es un plugin que escribe en tus notas:

- `vault_write`, `vault_move` y `vault_delete` cambian archivos del vault configurado sin
  preguntar. El borrado va a `.trash` por defecto; sólo `permanent: true` pide aprobación, con
  el hook de arriba.
- Cada tool ejecuta `obsn`, que se instala aparte (`pip install -e .`). El plugin no lo instala,
  no lo actualiza y no pinea su versión: corre lo que haya en `PATH`.
- En el primer indexado, `obsn` baja el modelo de embeddings con `fastembed` (~241 MB) a
  `~/.cache/fastembed`. Sin cuenta, sin API key, nada sale de la máquina.
- El índice es SQLite local y no guarda el texto de las notas: sólo términos, offsets de línea
  y vectores.

## Instalar

```bash
# desde el repo (recomendado: queda pinneado y actualizable)
hermes plugins install kastormdz/obsidian-rag#plugins/obsidian-rag --no-enable
hermes plugins enable obsidian-rag
```

Para desarrollo, sin instalar:

```bash
ln -s "$PWD/plugins/obsidian-rag" ~/.hermes/plugins/obsidian-rag
hermes plugins doctor plugins/obsidian-rag --ci   # valida sin instalar
```

Los tools aparecen en la sesión siguiente (`/new`), no en la que está corriendo.

## Configurar

```yaml
plugins:
  entries:
    obsidian-rag:
      obsn: ""            # vacío = buscarlo en PATH
      vault: ""           # carpeta con .obsidian/; vacío = OBS_RAG_VAULT
      timeout: 30         # segundos por llamada
```

## Por qué un subprocess y no importar `rag`

Medido en este equipo:

| | |
|---|---|
| `obsn rag` completo | **73 ms** |
| de eso, arranque del intérprete | 24 ms |
| `import rag.index` en el proceso del gateway | 33 ms **+ numpy/onnxruntime residentes** |

Ganar 24 ms no paga meter numpy y un modelo ONNX de 241 MB dentro del proceso del agente,
ni acoplar la versión del plugin al esquema del índice. Además, un fallo en la búsqueda no
se lleva puesto al agente, y `obsn` sigue siendo la única API: lo que se agregue al CLI
funciona acá sin tocar el plugin.

El subproceso recibe un **entorno mínimo** (PATH, HOME, TMPDIR, locale, TZ y las variables
`OBS_RAG_*` / `XDG_*`): las claves de proveedores y tokens del gateway no viajan a un hijo
que no las necesita.

## Pitfalls que costaron sangre

- **`obsn edit <path> replace "" <viejo> --file <tmp>`**: el cuerpo va de `--file`, pero
  `content` tiene que existir como positional (aunque sea vacío) porque `old` es el
  positional siguiente. Con `--file` primero, argparse se come el viejo como contenido y el
  reemplazo no ocurre. Está en `tools.py::write` con el comentario.
- **`OBS_RAG_VAULT` exportado en la shell** apunta todos los tools a otro vault, incluso si
  el que querés es el default. Lo mismo que ya documenta `bench/gate.sh`.
- **En un vault de 3 notas** una paráfrasis sin ninguna palabra en común queda debajo del
  piso semántico y devuelve vacío. Es del motor, no del plugin: en el vault real la misma
  consulta devuelve 5. Si escribís tests, usá una consulta con un término que exista.
- **`vault_status` justo después de escribir** puede mostrar el estado anterior: el reindex
  es asíncrono (~1,5 s de debounce). Esperá unos segundos antes de afirmar que no indexó.

## Verificar

```bash
hermes plugins doctor plugins/obsidian-rag --ci   # manifiesto + registro + drift
python3 tests/e2e_plugin.py                       # 38 chequeos contra un vault temporal
```
