# heavy-gate

**Correr muchos agentes de IA en paralelo en una sola notebook sin quedarte sin memoria.**

[Read in English](README.md) · [La historia detrás (postmortem)](docs/postmortem.es.md)

Cuando varios agentes de código (Claude Code, Codex, Cursor…) trabajan en paralelo, cada uno en su git worktree, la memoria no se va mientras *editan*: un agente usa unos 300–400 MB. Lo que mata la máquina es que **todos corren sus tests y builds al mismo tiempo**:
- `jest` usa por defecto *núcleos − 1* workers;
- `lerna`/`nx` paralelizan los builds;
- cada worker de `ts-jest` puede ocupar 2 GB.

En una MacBook de 16 GB, tres agentes corriendo `jest` a la vez llevaron `node` a **27 GB**. Se agotaron la memoria comprimida y el swap, y la máquina se congeló hasta que el watchdog del kernel la reinició.

heavy-gate lo resuelve sin limitar la cantidad de agentes. Lo que limita es **cuántos comandos pesados corren a la vez**:

| Pieza | Qué hace |
|---|---|
| **`heavy`** | Cola FIFO de toda la máquina para comandos pesados. N lugares (`flock`: el sistema operativo los libera si el proceso muere) y control de memoria libre antes de arrancar. Si cancelás un job, mueren todos sus procesos y no quedan workers huérfanos. |
| **`heavy-hook`** | Hook `PreToolUse` de Claude Code. Reescribe cualquier comando jest/vitest/tsc/lerna/nx/eslint/stryker/`npm test\|build\|lint` para que pase por `heavy`, así los agentes no pueden olvidarse. Respeta comillas: `grep 'jest' x` no se toca. |
| **`heavy-guard`** | Guardián de memoria (launchd en macOS, systemd en Linux). Si la memoria libre baja del 10%, mata **el proceso de test o build más grande**, y nunca tu navegador, Docker, editor ni agentes. En el peor caso falla un test, no hay kernel panic. Después `heavy` le avisa al agente que fue el guardián el que cortó la corrida. |

Sólo Python 3.8+ con la biblioteca estándar, sin dependencias. macOS y Linux.

---

## Paso a paso

### 1. Requisitos

- macOS o Linux.
- `python3` 3.8 o más nuevo. En macOS: `brew install python`, o el de `xcode-select --install`.
- Opcional: [Claude Code](https://claude.com/claude-code), para el hook automático.

### 2. Clonar

```sh
git clone https://github.com/LautaroAcosta/heavy-gate.git
cd heavy-gate
```

### 3. Instalar

```sh
./install.sh --claude-hook
```

Esto:
1. copia los scripts a `~/.local/share/heavy-gate` y enlaza `heavy`, `heavy-hook` y `heavy-guard` en `~/.local/bin`. Ese directorio tiene que estar en tu `PATH`.
2. crea `~/.heavy/config.json`.
3. levanta `heavy-guard` como servicio de usuario: LaunchAgent `dev.heavy-gate.guard` en macOS, `heavy-guard.service` en Linux.
4. con `--claude-hook`, **fusiona** el hook en `~/.claude/settings.json`. Conserva tus hooks y deja un backup al lado del archivo.

**¿Usás un orquestador que corre agentes con su propio `CLAUDE_CONFIG_DIR`?** Algunos lo hacen, por ejemplo los perfiles de Orca. Agregá esos directorios también:

```sh
./install.sh --claude-hook --claude-config-dir "/ruta/al/perfil/home"
```

¿No usás Claude Code? Instalá sin `--claude-hook` y mirá el paso 7.

### 4. Verificar

```sh
heavy status            # lugares, cola y memoria libre
heavy-guard --once      # nivel de memoria y a quién cortaría primero el guardián
```

En una sesión de Claude Code, pedile que corra `npx tsc --version`. Después:

```sh
tail -1 ~/.heavy/log.jsonl   # debería mostrar un evento "start" de ese comando
```

Si no aparece, abrí `/hooks` una vez en Claude Code, o reiniciá la sesión, para que recargue la configuración.

### 5. Ajustar

Editá `~/.heavy/config.json`. Se relee en cada chequeo, sin reiniciar nada.

| Clave | Default | Significado |
|---|---|---|
| `slots` | 3 | Comandos pesados permitidos a la vez. |
| `min_free` | 25 | Un job nuevo espera hasta que haya al menos este % de memoria disponible. Si no hay nada corriendo, arranca igual. En Linux también cuenta un límite de memoria de cgroup v2 (el de un contenedor, o el `MemoryMax` de un slice de systemd). |
| `poll_s` | 1 | Cada cuánto vuelve a mirar un job en cola. |
| `kill_below` | 10 | Por debajo de este % libre, el guardián mata el proceso de test o build más grande. |
| `warn_below` | 18 | Por debajo de este %, el guardián registra una advertencia. |
| `guard_poll_s` | 2 | Cada cuánto mira el guardián. |
| `guard_dry_run` | false | Registra a quién mataría, sin matarlo. |

**Regla práctica:**

```
slots ≈ (RAM − lo que usan normalmente navegador, Docker e IDE) / pico de memoria de un job pesado
```

Medí el pico con `heavy-guard --once` mientras corre un job. Hacé primero el paso 6: con jobs más livianos podés subir `slots`.

### 6. Hacer cada job más liviano (la mayor ganancia)

La cola limita *cuántos* jobs corren; esto limita *cuánto pesa* cada uno. El detalle está en [docs/jest-and-tsc-tuning.md](docs/jest-and-tsc-tuning.md). Resumen:

```js
// jest.config.js
module.exports = {
  maxWorkers: 2,                    // el default es núcleos - 1
  workerIdleMemoryLimit: '1GB',     // recicla workers que crecen (jest >= 29)
  transform: { '^.+\\.ts$': ['ts-jest', { isolatedModules: true }] }, // sin chequeo de tipos por worker
  // o: transform: { '^.+\\.(t|j)s$': '@swc/jest' }
};
```

Además:
- `lerna run build --concurrency 2`, o `nx run-many --parallel=2`.
- Chequear tipos una sola vez, con `tsc --noEmit`, y no dentro de cada worker de jest.
- Mientras iteran, que los agentes corran sólo los tests relacionados: `jest --findRelatedTests <archivos cambiados>`.

### 7. Otros agentes y uso manual

El hook es específico de Claude Code. Para cualquier otra cosa, anteponé `heavy`:

```sh
heavy npx jest
heavy npm run build
```

O que lo haga tu shell, en `~/.zshrc` o `~/.bashrc`:

```sh
jest() { heavy npx jest "$@"; }
tsc()  { heavy npx tsc "$@"; }
```

Contáselo a tus agentes en `AGENTS.md` / `CLAUDE.md`. Ejemplo:

> Los comandos pesados (jest, tsc, builds) pasan por `heavy`, una cola de toda la máquina. Si uno tarda en arrancar, está esperando un lugar o memoria libre: no lo canceles ni lo reintentes (`heavy status` muestra la cola). Mientras iterás, corré sólo los tests relacionados con `--maxWorkers=2`; la suite completa, una vez antes de terminar. Una línea `[heavy] heavy-guard killed` (código de salida 75 si el comando falló) significa que el guardián de memoria cortó la corrida: no lo tomes como un fallo del test; reintentá cuando haya memoria libre antes de cambiar código o tests. Si vuelve a fallar sin esa línea, es un fallo real.

### 8. Logs y métricas

```sh
# tiempo de espera en la cola
jq -s '[.[]|select(.event=="start")|.waited_s]|{jobs:length,avg:(add/length),max:max}' ~/.heavy/log.jsonl
# mínimo de memoria libre y pico de memoria total de node (una muestra por minuto)
jq -s '{min_free:(map(.level)|min), max_node_mb:(map(.node_mb)|max)}' ~/.heavy/mem.jsonl
# intervenciones del guardián
cat ~/.heavy/guard.jsonl
```

### 9. Problemas comunes

| Problema | Solución |
|---|---|
| Un comando "se cuelga" | Seguramente está en cola: `heavy status`. |
| Código de salida 75, o una línea `[heavy] heavy-guard killed` | No lo tomes como un fallo del test: faltó memoria y el guardián cortó un proceso de ese job. Antes de cambiar nada, reintentá cuando haya memoria libre, correlo solo, o usá menos workers (`--maxWorkers=2`). Si vuelve a fallar sin esa línea, es un fallo real y hay que tratarlo como tal. Si el comando sale con 0 igual (un pipe, `\|\|`, o el runner reintentó), se mantiene el 0 y sólo aparece el aviso: revisá que la salida esté completa. |
| Saltear la cola una vez | `HEAVY_BYPASS=1` dentro del comando. Para toda una sesión de Claude, arrancala con `HEAVY_DISABLE=1`. |
| El guardián no corre en macOS | `launchctl print gui/$(id -u)/dev.heavy-gate.guard` y revisá `~/.heavy/guard.err`. Los scripts no pueden estar en `~/Documents` ni `~/Desktop`: launchd no puede leerlos sin un permiso de privacidad y se queda trabado en `open()`. Por eso el instalador los copia a `~/.local/share`. |
| macOS pregunta "python quiere acceder a Documentos" | Corriste el guardián desde una carpeta protegida. Reinstalá con `./install.sh`. |
| Un comando liviano quedó en cola | Abrí un issue con el comando. El clasificador prefiere encolar de más que de menos. |

### 10. Desinstalar

```sh
./uninstall.sh                                   # scripts, guardián y hook en ~/.claude
./uninstall.sh --claude-config-dir "/ruta/..."   # también en otros directorios de config
./uninstall.sh --purge                           # además borra ~/.heavy (config y logs)
```

---

## Limitaciones

- macOS no tiene cgroups, así que no hay un tope duro de memoria por proceso. El guardián es una red de seguridad, no una garantía. Para topes duros, corré los tests en un contenedor (`docker run --memory=4g`) o en una máquina Linux remota.
- `heavy-guard` sólo reacciona a la memoria del host (`/proc/meminfo`); todavía no lee límites de cgroup. Dentro de un contenedor la cola espera según el límite del contenedor, pero la presión sobre ese límite por sí sola no hace que el guardián avise ni corte, así que el OOM killer del contenedor puede actuar primero. Con cgroup v1, `heavy` también usa sólo la memoria del host.
- La cola limita la concurrencia, no el tamaño de cada job. Un `jest` mal configurado (7 workers × 2 GB) puede ser enorme él solo: hacé el paso 6.
- El hook cubre sólo la herramienta Bash de Claude Code. Para otras herramientas, usá el prefijo manual o las funciones de shell.
- Los cortes del guardián sólo se avisan en comandos que corren por `heavy` (no con `HEAVY_BYPASS` ni `HEAVY_DISABLE`) y en procesos que siguen en el process group del job: uno que llama a `setsid` (o arranca desacoplado) sale del grupo, y si lo cortan no se avisa. El hook es `PreToolUse` y sólo puede avisarle al agente de antemano; cubrir el resto con un hook `PostToolUse` queda como siguiente paso.

## Tests

```sh
python3 -m unittest discover tests   # clasificador del hook, aviso de cortes del guardián, memoria en cgroups
sh tests/test_queue.sh               # cola: orden, códigos de salida, anidado, limpieza de huérfanos
```

## Licencia

MIT
