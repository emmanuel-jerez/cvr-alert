// Conservative backstop: commands assembled from variables, files written to
// disk, or other indirection can still get past it. The Git hooks are the gate.
// Treat quoted text and nested bodies as commands, even when that over-blocks.
import { readFileSync } from "node:fs";

function tokenize(command: string): { words: string[]; nested: string[] } {
  const words: string[] = [];
  const nested: string[] = [];
  const groups: { start: number; substitution: boolean }[] = [];
  let word = "";
  let wordStarted = false;
  let quote = "";
  let quoted = "";
  const append = (char: string) => {
    word += char;
    wordStarted = true;
    if (quote) quoted += char;
  };
  const finish = () => {
    if (wordStarted) words.push(word);
    word = "";
    wordStarted = false;
  };
  for (let index = 0; index < command.length; index++) {
    const char = command[index];
    if (char === undefined) continue;
    const next = command[index + 1];
    if (char === "\\" && quote !== "'" && next !== undefined) {
      if (!quote || next === '"' || next === "\\" || next === "$" || next === "`" || next === "\n") {
        if (next !== "\n") append(next);
        index++;
        continue;
      }
    }
    if (quote) {
      if (char === quote) {
        nested.push(quoted);
        quote = "";
        quoted = "";
      } else append(char);
    } else if (char === "'" || char === '"' || char === "`") {
      quote = char;
      wordStarted = true;
    } else if (char === "(") {
      finish();
      groups.push({ start: index + 1, substitution: command[index - 1] === "$" });
    } else if (char === ")") {
      finish();
      const group = groups.pop();
      if (group?.substitution) nested.push(command.slice(group.start, index));
    } else if (/[\s;&|<>]/u.test(char)) {
      finish();
    } else append(char);
  }
  finish();
  if (quote) nested.push(quoted);
  for (const group of groups) if (group.substitution) nested.push(command.slice(group.start));

  const setting = (value: string | undefined) => {
    if (value === undefined) return;
    nested.push(value);
    const equals = value.indexOf("=");
    if (equals >= 0) nested.push(value.slice(equals + 1));
  };
  for (const [index, token] of words.entries()) {
    if (token === "-c" || token === "--config-env") setting(words[index + 1]);
    else if (token.startsWith("-c")) setting(token.slice(2));
    else if (token.startsWith("--config-env=")) setting(token.slice(13));
  }
  return { words, nested };
}

const readFlags = new Set(["--local", "--global", "--system", "--worktree", "--show-origin", "--get", "--get-all"]);
const isGit = (word: string) => /(?:^|\/)git$/u.test(word);

// This is the only structural exception: a known read, with no setting value.
function readsHooksPath(words: readonly string[]): boolean {
  if (!isGit(words[0] ?? "") || words[1] !== "config" || words.at(-1)?.toLowerCase() !== "core.hookspath") return false;
  let index = words[2] === "get" ? 3 : 2;
  for (; index < words.length - 1; index++) {
    const token = words[index];
    if (token === "--file" || token === "-f") index++;
    else if (token === undefined || !readFlags.has(token)) return false;
  }
  return true;
}

function bypassRule(command: string): string | undefined {
  if (command.includes("ALLOW_PUSH_TO_MAIN")) return "ALLOW_PUSH_TO_MAIN is forbidden.";
  const pending = [{ text: command, read: false }];
  const seen = new Set<string>();
  const levels: { words: string[]; read: boolean }[] = [];
  // A worklist recursively examines nested commands without a call-stack limit.
  while (pending.length > 0) {
    const entry = pending.pop();
    if (entry === undefined) break;
    const key = `${entry.read ? "read" : "check"}:${entry.text}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const { words, nested } = tokenize(entry.text);
    const read = entry.read || readsHooksPath(words);
    levels.push({ words, read });
    // A read exempts its literal key, never commands embedded in other arguments.
    for (const text of nested) pending.push({ text, read: read && text.toLowerCase() === "core.hookspath" });
  }
  const mentionsGit = levels.some(({ words }) => words.some(isGit));
  for (const { words, read } of levels) {
    if (words.some((word) => word.includes("ALLOW_PUSH_TO_MAIN"))) return "ALLOW_PUSH_TO_MAIN is forbidden.";
    if (
      words.some(
        (word) => /^GIT_CONFIG_(?:COUNT|KEY_\d+|VALUE_\d+|PARAMETERS)=/iu.test(word) && /core\.hookspath/iu.test(word),
      )
    )
      return "core.hooksPath overrides through Git configuration environment variables are forbidden.";
    if (!mentionsGit) continue;
    if (words.some((word) => word.length >= "--no-v".length && "--no-verify".startsWith(word)))
      return "--no-verify is forbidden, including abbreviated long options.";
    if (words.includes("commit") && words.some((word) => /^-[^-\s]*n/u.test(word)))
      return "git commit -n, including short-option clusters, is forbidden.";
    if (!read && words.some((word) => /core\.hookspath/iu.test(word)))
      return "core.hooksPath overrides are forbidden; only read-only configuration queries are allowed.";
    if (
      (words.some((word) =>
        ["--remove-section", "--rename-section", "remove-section", "rename-section"].includes(word),
      ) &&
        words.some((word) => word.toLowerCase() === "core")) ||
      words.some((word) => /^--(?:remove|rename)-section=core$/iu.test(word))
    )
      return "Removing or renaming the core configuration section is forbidden.";
  }
  return undefined;
}

let payload: unknown;
try {
  payload = JSON.parse(readFileSync(0, "utf8"));
} catch {
  process.exit(0);
}
if (
  typeof payload !== "object" ||
  payload === null ||
  !("tool_name" in payload) ||
  payload.tool_name !== "Bash" ||
  !("tool_input" in payload)
)
  process.exit(0);
const input = payload.tool_input;
if (typeof input !== "object" || input === null || !("command" in input) || typeof input.command !== "string")
  process.exit(0);
const rule = bypassRule(input.command);
if (rule) {
  console.error(`Blocked by hook-bypass-guard: ${rule} Fix the cause instead of bypassing hooks; see AGENTS.md.`);
  process.exitCode = 2;
}
