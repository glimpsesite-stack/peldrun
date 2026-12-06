// frontend/scripts/extract-automation-schema.mjs

/**
 * Extract automation-only types from a full openapi-typescript schema.
 *
 * Uses the TypeScript compiler API (already a devDependency) to parse
 * the input. This handles every TypeScript construct that
 * openapi-typescript may emit (intersections, unions, conditional
 * types, template literals, multi-line JSDoc, etc.) without any
 * hand-rolled string parsing. The AST is authoritative; there is no
 * way to "mis-track" a brace or steal the wrong comment.
 *
 * Keeps:
 *   - entries in `paths` whose key starts with `/api/automation/`
 *   - every `operations` entry those paths reference
 *   - every `components.<schemas|responses|parameters|requestBodies|
 *     headers|pathItems>` entry referenced transitively
 *   - every `$defs` entry referenced transitively
 *
 * Fails loudly (non-zero exit) when:
 *   - input is missing,
 *   - no `/api/automation/*` path is present,
 *   - any transitive reference cannot be resolved (this almost always
 *     means the openapi.json was generated before the automation
 *     router was mounted — restart the backend, then regenerate the
 *     full schema).
 *
 * Usage:
 *   node scripts/extract-automation-schema.mjs <input> <output>
 */

import { readFileSync, writeFileSync, existsSync } from "node:fs";
import ts from "typescript";

const AUTOMATION_PREFIX = "/api/automation/";
const COMPONENT_SUBSECTIONS = [
  "schemas",
  "responses",
  "parameters",
  "requestBodies",
  "headers",
  "pathItems",
];

// ---------------------------------------------------------------------------
// AST helpers
// ---------------------------------------------------------------------------

function getPropertyKey(name) {
  if (ts.isIdentifier(name) || ts.isPrivateIdentifier(name)) {
    return name.text;
  }
  if (ts.isStringLiteral(name) || ts.isNumericLiteral(name)) {
    return name.text;
  }
  return name.getText();
}

/**
 * Return a Map of {key -> {key, fullText}} for every PropertySignature
 * directly inside `iface`.
 */
function extractProperties(iface, sf) {
  const props = new Map();
  if (!iface) return props;
  for (const member of iface.members) {
    if (!ts.isPropertySignature(member) || !member.name) continue;
    const key = getPropertyKey(member.name);
    // getFullText() includes leading trivia (JSDoc + whitespace).
    // trimEnd() drops only the trailing newline before the next member.
    const fullText = member.getFullText(sf).trimEnd();
    props.set(key, { key, fullText });
  }
  return props;
}

/**
 * Return a Map of {subsection -> Map<key -> {key, fullText}>} for
 * every type-literal subsection inside `components` (i.e. `schemas`,
 * `responses`, ...).
 */
function extractSubsections(iface, sf) {
  const subs = {};
  if (!iface) return subs;
  for (const member of iface.members) {
    if (!ts.isPropertySignature(member) || !member.name) continue;
    if (!member.type || !ts.isTypeLiteralNode(member.type)) continue;

    const subName = getPropertyKey(member.name);
    const map = new Map();
    for (const inner of member.type.members) {
      if (!ts.isPropertySignature(inner) || !inner.name) continue;
      const key = getPropertyKey(inner.name);
      const fullText = inner.getFullText(sf).trimEnd();
      map.set(key, { key, fullText });
    }
    subs[subName] = map;
  }
  return subs;
}

/**
 * Push every reference found in `entry.fullText` onto `queue`.
 * Ref format:
 *   "operations:NAME"
 *   "components:SUBSECTION:NAME"
 *   "$defs:NAME"
 */
function collectRefs(entry, queue) {
  const text = entry.fullText;
  for (const m of text.matchAll(
    /components\s*\[\s*"([^"]+)"\s*\]\s*\[\s*"([^"]+)"\s*\]/g
  )) {
    queue.push(`components:${m[1]}:${m[2]}`);
  }
  for (const m of text.matchAll(/operations\s*\[\s*"([^"]+)"\s*\]/g)) {
    queue.push(`operations:${m[1]}`);
  }
  for (const m of text.matchAll(/\$defs\s*\[\s*"([^"]+)"\s*\]/g)) {
    queue.push(`$defs:${m[1]}`);
  }
}

function indent(text, spaces) {
  const pad = " ".repeat(spaces);
  return text
    .split("\n")
    .map((line) => (line.length > 0 ? pad + line : line))
    .join("\n");
}

// ---------------------------------------------------------------------------
// Entry point
// ---------------------------------------------------------------------------

function main() {
  const [input, output] = process.argv.slice(2);

  if (!input || !output) {
    console.error(
      "Usage: node scripts/extract-automation-schema.mjs <input> <output>"
    );
    process.exit(2);
  }
  if (!existsSync(input)) {
    console.error(`Input not found: ${input}`);
    process.exit(1);
  }

  const text = readFileSync(input, "utf8");
  console.error(`[extract] Reading ${input} (${text.length} bytes)`);

  // Parse with the TypeScript compiler API. `setParentNodes=true`
  // is required for getFullText() to return leading trivia.
  const sf = ts.createSourceFile(
    input,
    text,
    ts.ScriptTarget.Latest,
    true,
    ts.ScriptKind.TS
  );

  // Collect every exported top-level interface by name.
  const interfaces = new Map();
  for (const stmt of sf.statements) {
    if (
      ts.isInterfaceDeclaration(stmt) &&
      stmt.name &&
      stmt.modifiers?.some(
        (m) => m.kind === ts.SyntaxKind.ExportKeyword
      )
    ) {
      interfaces.set(stmt.name.text, stmt);
    }
  }

  const paths = extractProperties(interfaces.get("paths"), sf);
  const operations = extractProperties(interfaces.get("operations"), sf);
  const defs = extractProperties(interfaces.get("$defs"), sf);
  const components = extractSubsections(interfaces.get("components"), sf);

  console.error(
    `[extract]   paths=${paths.size} operations=${operations.size} ` +
      `schemas=${components.schemas?.size ?? 0} $defs=${defs.size}`
  );

  // Select paths under /api/automation/.
  const automationPaths = new Map();
  for (const [key, entry] of paths) {
    if (key.startsWith(AUTOMATION_PREFIX)) {
      automationPaths.set(key, entry);
    }
  }
  if (automationPaths.size === 0) {
    console.error(
      `[extract] No path starts with "${AUTOMATION_PREFIX}".`
    );
    console.error(
      `[extract] Verify that the backend mounted the automation router ` +
        `when openapi.json was generated.`
    );
    process.exit(1);
  }

  // Fixed-point closure.
  const selectedPaths = new Set();
  const selectedOperations = new Set();
  const selectedComponents = {};
  for (const sub of COMPONENT_SUBSECTIONS) {
    selectedComponents[sub] = new Set();
  }
  const selectedDefs = new Set();
  const queue = [];

  for (const [key, entry] of automationPaths) {
    selectedPaths.add(key);
    collectRefs(entry, queue);
  }

  const visited = new Set();
  const unresolved = [];

  while (queue.length > 0) {
    const ref = queue.shift();
    if (visited.has(ref)) continue;
    visited.add(ref);

    const parts = ref.split(":");
    const kind = parts[0];

    if (kind === "operations") {
      const name = parts[1];
      if (selectedOperations.has(name)) continue;
      const entry = operations.get(name);
      if (!entry) {
        unresolved.push(ref);
        continue;
      }
      selectedOperations.add(name);
      collectRefs(entry, queue);
    } else if (kind === "components") {
      const sub = parts[1];
      const name = parts[2];
      const bag = selectedComponents[sub];
      if (!bag) {
        unresolved.push(ref);
        continue;
      }
      if (bag.has(name)) continue;
      const entry = components[sub]?.get(name);
      if (!entry) {
        unresolved.push(ref);
        continue;
      }
      bag.add(name);
      collectRefs(entry, queue);
    } else if (kind === "$defs") {
      const name = parts[1];
      if (selectedDefs.has(name)) continue;
      const entry = defs.get(name);
      if (!entry) {
        unresolved.push(ref);
        continue;
      }
      selectedDefs.add(name);
      collectRefs(entry, queue);
    } else {
      unresolved.push(ref);
    }
  }

  if (unresolved.length > 0) {
    console.error(
      `[extract] WARNING: ${unresolved.length} unresolved ref(s):`
    );
    for (const ref of unresolved.slice(0, 30)) {
      console.error(`[extract]   ${ref}`);
    }
    if (unresolved.length > 30) {
      console.error(
        `[extract]   ... and ${unresolved.length - 30} more`
      );
    }
    console.error(
      `[extract] These refs are not defined in components.* or $defs ` +
        `of the input file. This usually means the input was ` +
        `generated from an openapi.json that did not include the ` +
        `automation router.`
    );
    process.exit(1);
  }

  // Emit output.
  const parts = [
    "/**",
    " * Auto-generated by scripts/extract-automation-schema.mjs",
    " *",
    " * Do NOT edit by hand. Regenerate with:",
    " *   node scripts/extract-automation-schema.mjs <input> <output>",
    " *",
    " * Covers only the /api/automation/v1/* slice of the backend.",
    " */",
    "",
  ];

  parts.push("export interface paths {");
  for (const key of selectedPaths) {
    parts.push(indent(automationPaths.get(key).fullText.trim(), 4));
  }
  parts.push("}");
  parts.push("");

  parts.push("export interface components {");
  for (const sub of COMPONENT_SUBSECTIONS) {
    const bag = selectedComponents[sub];
    if (bag.size === 0) {
      parts.push(`    ${sub}: never;`);
      continue;
    }
    parts.push(`    ${sub}: {`);
    for (const name of bag) {
      parts.push(indent(components[sub].get(name).fullText.trim(), 8));
    }
    parts.push("    };");
  }
  parts.push("}");
  parts.push("");

  parts.push("export interface operations {");
  for (const name of selectedOperations) {
    parts.push(indent(operations.get(name).fullText.trim(), 4));
  }
  parts.push("}");
  parts.push("");

  if (selectedDefs.size > 0) {
    parts.push("export type $defs = {");
    for (const name of selectedDefs) {
      parts.push(indent(defs.get(name).fullText.trim(), 4));
    }
    parts.push("};");
    parts.push("");
  }

  const outputText = parts.join("\n");
  writeFileSync(output, outputText, "utf8");

  const componentCount = Object.values(selectedComponents).reduce(
    (a, s) => a + s.size,
    0
  );
  console.error(
    `[extract] Done -> ${output} (${outputText.length} bytes) ` +
      `[paths=${selectedPaths.size} operations=${selectedOperations.size} ` +
      `components=${componentCount} $defs=${selectedDefs.size}]`
  );
}

main();
