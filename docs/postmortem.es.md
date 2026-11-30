# Muchos agentes de IA en paralelo hicieron reventar una MacBook de 16 GB: diagnóstico y solución

> Postmortem real del 30/11/2026. Los números salen de los logs de la máquina.

## TL;DR

- **Qué pasó.** Trabajo con muchos agentes de código (Claude Code, orquestados con Orca), cada uno en su propio git worktree. Varios corrieron sus tests al mismo tiempo.
- **El pico.** Cada `jest` levantó 7 workers de ~2 GB. Los procesos `node` sumaron **~27 GB en una máquina de 16 GB**.
- **La consecuencia.** macOS agotó la memoria comprimida y el swap, se congeló 90 s y el *watchdog* del kernel la reinició (kernel panic).
- **El problema no era la cantidad de agentes.** Un agente que edita usa unos 300–400 MB. Lo que mata la máquina son **los comandos pesados que todos lanzan a la vez**.
- **La solución no fue "usar menos agentes".**
  - Una **cola de toda la máquina** para los comandos pesados, y sólo para esos.
  - Un **hook** que se los mete en la cola a los agentes sin que tengan que acordarse.
  - Un **guardián** que, si igual se llena la memoria, corta el proceso de test más grande.
  - **Jobs más livianos.**

## 1. El síntoma

La Mac (MacBook Pro M1, 16 GB, 8 núcleos) se colgó por completo y se reinició sola. Al volver, el *load average* estaba en **409**.

## 2. Diagnóstico

### 2.1 Kernel panic

```sh
last reboot shutdown | head
ls -lt /Library/Logs/DiagnosticReports/ | head
# panic-full-....panic  +  ResetCounter-....diag  (Boot faults: wdog,reset_in_1)
```

```
panic(cpu 2 ...): watchdog timeout: no checkins from watchdogd in 90 seconds
...
Compressor Info: 23% of compressed pages limit (OK) and 100% of segments limit (BAD)
                 with 19 swapfiles and LOW swap space
```

El *watchdog* no es la causa, es el síntoma: el sistema estuvo 90 s sin poder hacer nada. La causa está en la línea del compresor:
- macOS comprime la memoria antes de mandarla a swap;
- el compresor llegó al 100% de sus segmentos;
- había 19 archivos de swap y casi nada libre.

Es decir, **memoria agotada**.

### 2.2 ¿Quién se comió la memoria?

El `.panic` completo es JSON. Uno de sus campos, `processByPid`, es una foto de cada proceso con su memoria residente, su padre y su *coalition* (el grupo al que pertenece, como una terminal). Lo agrupamos con un script:

```python
import json, collections
f = open(path).read()
body = json.loads(f[f.index('\n') + 1:])      # la primera línea es un header
procs = body['processByPid']
by_name = collections.Counter()
for p in procs.values():
    by_name[p['procname']] += p.get('residentMemoryBytes', 0)
```

**Por nombre de proceso:**

| Proceso | Cantidad | Memoria |
|---|---|---|
| `node` | 58 | **27.0 GB** |
| Chrome (renderers) | 45 | 7.5 GB |
| VM de Docker | 1 | 2.4 GB |
| Claude Code (agentes) | 10 | 1.8 GB |

**Por cadena de padres:**

| Memoria | Procesos | Cadena |
|---|---|---|
| **14.6 GB** | 7 workers de ~2.1 GB | `zsh → node → node → node → node → [7 workers]` |
| 4.7 GB | 7 workers | `agente → zsh → node → [7 workers]` |
| 3.1 GB | 7 workers | otra rama del primer árbol |

**El 7 es la pista.** Es el default de jest para `maxWorkers`: núcleos − 1. Eran **tres corridas de tests en paralelo con 7 workers cada una**.

### 2.3 ¿Por qué 2 GB por worker?

En el monorepo del backend (lerna, 25 servicios NestJS):

- **Todos los servicios usan `ts-jest` con chequeo de tipos completo.** Cada worker carga el compilador de TypeScript, que además tiene un leak conocido en ese modo.
- **Ninguno fija `maxWorkers`.** Rige el default: 7.
- **El script raíz es `lerna run test`.** Corre varios servicios en paralelo, cada uno con su jest de 7 workers, y eso multiplica.
- **Un servicio ya tenía `--max-old-space-size=8192`.** Es el mismo problema, tapado.
- **En el monorepo de paquetes, `lerna run build` lanza unos 6 `tsc` en paralelo.** Y cada worktree recompila todo.

### 2.4 Y estaba por volver a pasar

Al reiniciar, el orquestador relanzó a los agentes y en un minuto ya había dos `lerna run build` con 12 `tsc`, un `jest`, 42 procesos `node` y ~70 MB libres.

## 3. Cómo lo resuelve otra gente

1. **Nadie hace entrar 10 agentes en 16 GB volviendo liviano cada agente.** El patrón es: **los agentes editan libres y lo pesado pasa por una cola global** (`flock`, `sem` de GNU parallel, *agent-flock*).
2. **macOS no permite topes de memoria por árbol de procesos.** No hay cgroups y `ulimit -v` no funciona. El único tope real es una VM o contenedor Linux, o una máquina remota.
3. **jest:** `maxWorkers` bajo, `workerIdleMemoryLimit`, sacar el chequeo de tipos (`isolatedModules` o `@swc/jest`) y correr sólo los tests relacionados.
4. **Builds:** limitar la concurrencia y compartir el caché entre worktrees.
5. **Más allá de ~4–5 agentes pesados**, mandar los tests a máquinas remotas o a CI.

## 4. La solución, por capas

**Principio:** no limitar a los agentes, limitar **lo que hacen a la vez**.

1. **`heavy`, la cola.**
   - N lugares con `flock`: el sistema operativo los libera si el proceso muere, así que nunca quedan trabados.
   - No arranca si la memoria libre está por debajo del 25%.
   - Es FIFO, para que ningún agente espere para siempre.
   - Corre cada job en su propio grupo de procesos: si lo cancelan, mueren también los workers.
2. **`heavy-hook`.** Pedirle a un agente "acordate de usar `heavy`" no alcanza. Claude Code tiene hooks `PreToolUse` que pueden **reescribir** el comando (`updatedInput`). El hook detecta los comandos pesados y los envuelve en `heavy`.
3. **`heavy-guard`.** Servicio de usuario que mira la memoria cada 2 s. Por debajo del 10% mata el proceso de test o build más grande. En el peor caso falla un test, no se reinicia la máquina.
4. **Reglas para los agentes.** Sólo los tests relacionados mientras iteran, `--maxWorkers=2`, y nunca `lerna run test` del repo entero.
5. **Jobs más livianos.** `isolatedModules` o `@swc/jest`, `maxWorkers: 2`, `workerIdleMemoryLimit`. Es lo que de verdad baja cada job de ~14 GB a 1–2 GB.

## 5. Resultados medidos (jobs más livianos)

Cambio aplicado en el monorepo: `ts-jest` en modo transpilación (`tsconfig: { isolatedModules: true }`), `maxWorkers: 2` y `workerIdleMemoryLimit: '1GB'` en las 25 configs, y `lerna run test --concurrency 2`. Medición en tres servicios, de a uno, con caché limpia. El pico de memoria suma jest y todos sus workers, con muestras de `ps` cada 0.5 s.

| Servicio | Tiempo antes | Tiempo después | Pico antes | Pico después |
|---|---|---|---|---|
| A (2572 tests) | 265 s | 30 s | 3.5 GB | 2.3 GB |
| B (277 tests) | 13 s | 5 s | 5.5 GB | 1.2 GB |
| C (275 tests, antes con 8 GB de heap) | 27 s | 8 s | 3.9 GB | 1.4 GB |

- **Los resultados test por test son idénticos** en los 25 servicios.
- **Velocidad:** entre 2.5× y 9× más rápido.
- **Memoria:** entre 35% y 78% menos.
- **Peor corrida:** ~2.3 GB, contra los ~27 GB del incidente.

**Detalle a tener en cuenta.** En modo transpilación, `emitDecoratorMetadata` emite `design:type = Object` para tipos importados. Las columnas de TypeORM que usan un enum importado necesitan `type: 'varchar'` explícito. El esquema no cambia: Postgres lo normaliza igual.

**El costo:** jest ya no chequea tipos. Hay que tener un `tsc --noEmit` en otro lado: en CI y en el hook de cierre del agente.

## 6. Los problemas que no salen en los tutoriales

- **TCC bloqueando a launchd.** El guardián se quedó colgado en `open()` de su propio script. Lo vimos con `sample <pid>`: `_io_open → __open`. Python intentaba leer un archivo en `~/Documents` y macOS esperaba un permiso de privacidad. Solución: instalar los scripts en `~/.local/share`.
- **La cola no era justa.** La primera versión dejaba que cualquiera que encontrara un lugar libre lo tomara, y uno podía quedar esperando para siempre. Ahora todos se anotan al llegar y pasa el más antiguo.
- **Workers huérfanos.** Si matás sólo el proceso principal de jest, los workers quedan vivos comiendo memoria. Por eso el job corre en su propio grupo de procesos y se mata el grupo entero.
- **Falsos positivos del hook.** La primera versión cortaba el comando por `|` y marcaba como pesado un `sed 's/(test|build|jest)/…/'`. Ahora separa con `shlex` respetando comillas, y hay 30+ casos de test.
- **Agentes con otra configuración.** El orquestador corre a los agentes con su propio `CLAUDE_CONFIG_DIR`, así que el hook tenía que estar también en esa configuración.

## 7. Lecciones

1. **Un kernel panic por *watchdog* casi nunca es "el watchdog".** Leé el resto del `.panic`: la línea del compresor y `processByPid` te dicen quién fue.
2. **Con agentes en paralelo, el cuello de botella no es la cantidad de agentes sino la simultaneidad de comandos pesados.** Encolá lo pesado, no a los agentes.
3. **Los defaults escalan mal.** `maxWorkers = núcleos − 1` está bien para una persona y es un desastre con tres agentes.
4. **Las reglas para agentes se hacen cumplir con hooks, no con prompts.**
5. **macOS no tiene cgroups.** El control va en tu herramienta o en una VM o máquina remota.
6. **`flock` es el semáforo ideal:** el sistema operativo lo libera cuando el proceso muere.

## Fuentes

- jest `workerIdleMemoryLimit`: https://jestjs.io/docs/configuration · https://github.com/jestjs/jest/issues/11956
- ts-jest `isolatedModules`: https://kulshekhar.github.io/ts-jest/docs/getting-started/options/isolatedModules · leak: https://github.com/kulshekhar/ts-jest/issues/2015
- @swc/jest: https://github.com/modelcontextprotocol/typescript-sdk/pull/916 · https://github.com/mswjs/msw/pull/1457
- Worktrees en paralelo compartiendo RAM: https://dev.to/koenvg/when-worktrees-share-ram-gba
- `sem` (GNU parallel): https://manpages.ubuntu.com/manpages/jammy/man1/sem.1.html
- Caché de Nx entre worktrees: https://nx.dev/docs/kb/change-cache-location
- macOS sin límites de memoria por proceso: https://developer.apple.com/forums/thread/856087 · https://golang.org/issue/63338
- Presión de memoria en macOS: https://newosxbook.com/articles/MemoryPressure.html
