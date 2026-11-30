# Making each heavy job lighter

`heavy` limits **how many** heavy commands run at once. This page is about **how big** each one is. Together they set your peak memory:

```
peak ≈ slots × (workers per job × memory per worker + main process)
```

## jest

### 1. Fewer workers

```js
// jest.config.js
module.exports = {
  maxWorkers: 2,           // or '25%'. Default: cores - 1 (7 on an 8-core machine)
};
```

Agents can also pass `--maxWorkers=2` on the CLI.

### 2. Recycle leaky workers

```js
module.exports = {
  workerIdleMemoryLimit: '1GB',   // jest >= 29, root config only
};
```

After each test file, a worker using more than the limit is restarted. This is jest's documented workaround for the memory growth seen with Node ≥ 16 ([jest#11956](https://github.com/jestjs/jest/issues/11956)).

### 3. Stop type-checking inside every worker

With full type-checking, `ts-jest` loads a TypeScript language service in **each** worker, and it is known to grow ([ts-jest#2015](https://github.com/kulshekhar/ts-jest/issues/2015)). Type-check once with `tsc --noEmit` instead, using one of these:

**Option A: ts-jest, transpile only (smallest change)**

```js
transform: { '^.+\\.ts$': ['ts-jest', { isolatedModules: true }] },
```

**Option B: @swc/jest (fastest)**

```sh
npm i -D @swc/core @swc/jest
```

```js
transform: { '^.+\\.(t|j)sx?$': ['@swc/jest'] },
```

For **NestJS** or any code that relies on decorators and `emitDecoratorMetadata`, configure swc. Without this, dependency injection breaks:

```json
// .swcrc
{
  "jsc": {
    "parser": { "syntax": "typescript", "decorators": true },
    "transform": { "legacyDecorator": true, "decoratorMetadata": true },
    "target": "es2021"
  },
  "module": { "type": "commonjs" }
}
```

Public reports show roughly 2–2.5× faster runs after switching. See, for example, [modelcontextprotocol/typescript-sdk#916](https://github.com/modelcontextprotocol/typescript-sdk/pull/916) and [mswjs/msw#1457](https://github.com/mswjs/msw/pull/1457).

### 4. Run less

```sh
jest --findRelatedTests $(git diff --name-only origin/main...)   # only tests touching your changes
jest --onlyChanged
```

Run the full suite once, before finishing, not on every iteration.

## Monorepo builds (lerna / nx)

```sh
lerna run build --concurrency 2
nx run-many -t build --parallel=2      # or "parallel": 2 in nx.json
```

- **Share the cache across worktrees.** Recent Nx versions keep the cache outside the repo, shared by every worktree of the same repository. Don't set `NX_CACHE_DIRECTORY` per worktree, or you lose that ([docs](https://nx.dev/docs/kb/change-cache-location)).
- **`NODE_OPTIONS=--max-old-space-size=3072`** caps the V8 heap of each node process. It doesn't cap total memory, but it makes a runaway process fail fast instead of eating swap.
- **Don't "fix" an out-of-memory test by raising `--max-old-space-size` to 8 GB.** That hides the problem until several run at once.

## Hard caps

macOS has no supported way to cap a process tree's memory: no cgroups, and `ulimit -v` doesn't work. If you need a hard ceiling, run the heavy work in a Linux container or VM:

```sh
docker run --rm --memory=4g --memory-swap=4g -v "$PWD":/app -w /app node:22 npx jest
```

Or move it to a remote Linux machine or CI, where `systemd-run --user -p MemoryMax=4G …` works.
