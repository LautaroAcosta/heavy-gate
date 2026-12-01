"""Classifier tests for heavy-hook. Run: python3 -m unittest discover tests"""
import json
import os
import subprocess
import unittest

HOOK = os.path.join(os.path.dirname(__file__), "..", "bin", "heavy-hook")

HEAVY = [
    "npx jest --maxWorkers=2 src/x",
    "cd services/api && npm test -- --findRelatedTests a.ts",
    "npm run build",
    "npx lerna run build",
    "lerna run test --scope x",
    "NODE_ENV=test npx tsc --noEmit",
    "npm run test:e2e",
    "npx nx run-many -t build",
    "npm exec jest -- src",
    "node node_modules/.bin/jest x",
    "yarn build",
    "pnpm test",
    "npx stryker run",
    "npm run test:mutation",
    "npx vitest run",
    "cd a\nnpx jest b",
    "(cd a; npm test) 2>&1 | tail -5",
    "python3 - <<'EOF'\nprint(1)\nEOF\nnpx jest src",
    # options before the subcommand; some take a value, and `-w` does in npm but not in pnpm
    "pnpm --filter web test",
    "pnpm -F web run build",
    "pnpm --filter=web test",
    "pnpm -C apps/web run lint",
    "pnpm -r test",
    "pnpm -w run build",
    "pnpm --filter web exec vitest run",
    "npm --prefix apps/web test",
    "npm -w web run build",
    "bun --cwd apps/web test",
    "bun --filter web build",
    # a local binary run through the package manager
    "pnpm vitest run",
    "bun vitest run",
]

LIGHT = [
    "git status",
    "grep -rn jest package.json",
    "cat jest.config.js",
    "ls node_modules/.bin/tsc",
    "npm install",
    "npm run dev",
    "rg 'npm test' docs",
    "echo tsc",
    "npx prettier --write .",
    "heavy npx jest",
    "HEAVY_BYPASS=1 npx jest",
    "docker compose up -d",
    "sed -i '' 's/(test|build|jest)/x/' f",
    "grep -n 'bin/(jest' f",
    "echo '{\"command\":\"npx stryker run\"}' | jq .",
    "git commit -F - <<'EOF'\nfix: make npm test faster\n\nnpx jest no longer flaky\nEOF",
    "cat > notes.md <<EOF\nrun tsc then jest\nEOF",
    # package commands whose argument is a heavy name, and light scripts behind options
    "pnpm add -D vitest",
    "pnpm why jest",
    "bun add -d vitest",
    "pnpm --filter web dev",
    "pnpm -C apps/web install",
    "npm --prefix apps/web install",
]


def run_hook(command, tool="Bash"):
    payload = json.dumps({"tool_name": tool, "tool_input": {"command": command, "timeout": 5}})
    env = dict(os.environ, HEAVY_BIN="/usr/local/bin/heavy")
    env.pop("HEAVY_DISABLE", None)
    out = subprocess.run(["python3", "-I", HOOK], input=payload, capture_output=True, text=True, env=env)
    return out.stdout.strip()


class HookTest(unittest.TestCase):
    def test_heavy_commands_are_wrapped(self):
        for cmd in HEAVY:
            with self.subTest(cmd=cmd):
                out = run_hook(cmd)
                self.assertTrue(out, f"expected wrap: {cmd!r}")
                new = json.loads(out)["hookSpecificOutput"]["updatedInput"]
                self.assertTrue(new["command"].startswith("/usr/local/bin/heavy "))
                self.assertEqual(new["timeout"], 5, "other tool_input fields must be preserved")

    def test_light_commands_pass_through(self):
        for cmd in LIGHT:
            with self.subTest(cmd=cmd):
                self.assertEqual(run_hook(cmd), "", f"expected no wrap: {cmd!r}")

    def test_other_tools_ignored(self):
        self.assertEqual(run_hook("npx jest", tool="Read"), "")

    def test_context_explains_guard_kills(self):
        context = json.loads(run_hook("npx jest"))["hookSpecificOutput"]["additionalContext"]
        queued, killed = context.split("Cut by the memory guard")
        self.assertIn("do not cancel or retry", queued)
        self.assertIn("heavy-guard killed", killed)
        self.assertIn("75", killed)
        self.assertIn("retry it when more memory is free", killed)
        self.assertIn("real failure", killed)

    def test_wrapped_command_round_trips(self):
        cmd = "cd 'dir with spaces' && npx jest 'it \"quotes\"'"
        new = json.loads(run_hook(cmd))["hookSpecificOutput"]["updatedInput"]["command"]
        import shlex
        argv = shlex.split(new)
        self.assertEqual(argv[-1], cmd)
        self.assertEqual(argv[-2], "-c")


if __name__ == "__main__":
    unittest.main()
