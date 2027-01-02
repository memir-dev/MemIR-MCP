#!/usr/bin/env node
/**
 * Independent TypeScript symbol indexer using the official TypeScript Compiler API.
 * Never uses MemIR. Emits JSON mapping relative file paths to symbol lists:
 *   { file, qualname, name, kind, start, end, toplevel }
 *
 * Usage:
 *   node ts_symbols.mjs --root <repo_dir> [--ts <path/to/typescript>]
 *   (reads JSON array of relative .ts/.tsx paths from stdin)
 */
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);

function loadTypeScript(explicitPath) {
  const candidates = [
    explicitPath,
    process.env.MEMIR_BENCH_TS_MODULE,
    path.join(__dirname, ".cache", "ts-tools", "node_modules", "typescript"),
    "typescript",
  ].filter(Boolean);
  for (const cand of candidates) {
    try {
      return require(cand);
    } catch {
      // try next
    }
  }
  throw new Error(
    "TypeScript 5.x compiler package not found. Install into benchmarks/memir_bench/.cache/ts-tools: " +
      "npm install --prefix benchmarks/memir_bench/.cache/ts-tools typescript@5.8.3"
  );
}

function parseArgs(argv) {
  let root = process.cwd();
  let tsPath = null;
  for (let i = 2; i < argv.length; i++) {
    if (argv[i] === "--root" && argv[i + 1]) {
      root = argv[++i];
    } else if (argv[i] === "--ts" && argv[i + 1]) {
      tsPath = argv[++i];
    }
  }
  return { root: path.resolve(root), tsPath };
}

function lineOf(sf, pos) {
  return sf.getLineAndCharacterOfPosition(pos).line + 1;
}

function indexFile(ts, root, rel) {
  const full = path.join(root, rel);
  let src;
  try {
    src = fs.readFileSync(full, "utf8");
  } catch {
    return [];
  }
  const scriptKind = rel.endsWith(".tsx") ? ts.ScriptKind.TSX : ts.ScriptKind.TS;
  const sf = ts.createSourceFile(rel, src, ts.ScriptTarget.Latest, true, scriptKind);
  const out = [];

  for (const stmt of sf.statements) {
    if (ts.isFunctionDeclaration(stmt) && stmt.name && stmt.body) {
      const name = stmt.name.text;
      const start = lineOf(sf, stmt.getStart(sf));
      const end = lineOf(sf, stmt.getEnd());
      out.push({ file: rel, qualname: name, name, kind: "function", start, end, toplevel: true });
    } else if (ts.isClassDeclaration(stmt) && stmt.name) {
      const clsName = stmt.name.text;
      const clsStart = lineOf(sf, stmt.name.getStart(sf));
      const clsEnd = lineOf(sf, stmt.getEnd());
      out.push({ file: rel, qualname: clsName, name: clsName, kind: "class", start: clsStart, end: clsEnd, toplevel: true });
      for (const member of stmt.members) {
        if (ts.isMethodDeclaration(member) && member.body && member.name && ts.isIdentifier(member.name)) {
          const mname = member.name.text;
          const mStart = lineOf(sf, member.getStart(sf));
          const mEnd = lineOf(sf, member.getEnd());
          out.push({
            file: rel,
            qualname: `${clsName}.${mname}`,
            name: mname,
            kind: "method",
            start: mStart,
            end: mEnd,
            toplevel: false,
          });
        }
      }
    } else if (ts.isInterfaceDeclaration(stmt) && stmt.name) {
      const name = stmt.name.text;
      out.push({
        file: rel,
        qualname: name,
        name,
        kind: "interface",
        start: lineOf(sf, stmt.getStart(sf)),
        end: lineOf(sf, stmt.getEnd()),
        toplevel: true,
      });
    } else if (ts.isTypeAliasDeclaration(stmt) && stmt.name) {
      const name = stmt.name.text;
      out.push({
        file: rel,
        qualname: name,
        name,
        kind: "type",
        start: lineOf(sf, stmt.getStart(sf)),
        end: lineOf(sf, stmt.getEnd()),
        toplevel: true,
      });
    } else if (ts.isEnumDeclaration(stmt) && stmt.name) {
      const name = stmt.name.text;
      out.push({
        file: rel,
        qualname: name,
        name,
        kind: "enum",
        start: lineOf(sf, stmt.getStart(sf)),
        end: lineOf(sf, stmt.getEnd()),
        toplevel: true,
      });
    } else if (ts.isVariableStatement(stmt)) {
      const stmtStart = lineOf(sf, stmt.getStart(sf));
      for (const decl of stmt.declarationList.declarations) {
        if (
          ts.isIdentifier(decl.name) &&
          decl.initializer &&
          (ts.isArrowFunction(decl.initializer) || ts.isFunctionExpression(decl.initializer))
        ) {
          const name = decl.name.text;
          const start = stmt.declarationList.declarations.length === 1 ? stmtStart : lineOf(sf, decl.getStart(sf));
          const end = lineOf(sf, decl.getEnd());
          out.push({ file: rel, qualname: name, name, kind: "function", start, end, toplevel: true });
        }
      }
    }
  }
  return out;
}

const { root, tsPath } = parseArgs(process.argv);
const ts = loadTypeScript(tsPath);
const input = fs.readFileSync(0, "utf8").trim();
const files = input ? JSON.parse(input) : [];
const result = {};
for (const rel of files) {
  if (rel.endsWith(".ts") || rel.endsWith(".tsx")) {
    result[rel] = indexFile(ts, root, rel);
  }
}
process.stdout.write(JSON.stringify({ ts_version: ts.version, symbols: result }) + "\n");
