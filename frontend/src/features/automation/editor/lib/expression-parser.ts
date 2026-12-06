// frontend/src/features/automation/editor/lib/expression-parser.ts

/**
 * Minimal expression parser for the `{{ … }}` syntax used in node
 * parameters.
 *
 * Scope
 * -----
 * Only field access is supported:
 *
 *   {{trigger.status}}
 *   {{node_1.output.items[0].name}}
 *   {{user["full name"]}}
 *
 * Arbitrary code (function calls, operators, `eval`) is REJECTED.
 * This is not a limitation — it is the security model: node
 * parameters are authored by non-technical users, and the backend
 * evaluator only resolves data paths. The frontend mirrors that
 * grammar so that invalid input is caught before a round-trip.
 */

export interface ExpressionToken {
  /** The raw matched substring, e.g. `{{trigger.status}}`. */
  raw: string;
  /** The trimmed path inside the braces, e.g. `trigger.status`. */
  path: string;
  /** Start index in the original string. */
  start: number;
  /** End index (exclusive) in the original string. */
  end: number;
}

export interface ExpressionValidation {
  valid: boolean;
  tokens: ExpressionToken[];
  /** First problem encountered, if any. */
  error?: string;
}

/**
 * Matches `{{ anything-without-braces }}`. Non-greedy on the inner
 * content so that adjacent expressions do not consume each other.
 */
const EXPRESSION_REGEX = /\{\{\s*([^{}]+?)\s*\}\}/g;

/**
 * Valid data path grammar:
 *   segment        := identifier | index | bracket_string
 *   identifier     := [a-zA-Z_$][a-zA-Z0-9_$]*
 *   index          := '[' digit+ ']'
 *   bracket_string := '["' <any non-quote> '"' | "'" <any non-quote> "'"
 *
 * Examples accepted:
 *   trigger.status
 *   node_1.output.items[0].name
 *   user["full name"]
 *
 * Examples rejected:
 *   trigger.status()         (function call)
 *   trigger?.status          (optional chaining — backend does not support)
 *   a + b                    (operators)
 *   process.exit()           (arbitrary code)
 */
const PATH_SEGMENT_REGEX =
  /^(?:[a-zA-Z_$][a-zA-Z0-9_$]*|\[\d+\]|\["[^"]*"\]|\['[^']*'\])$/;

function validatePath(path: string): string | null {
  if (!path) return "Empty expression";
  if (path.trim() !== path) return "Unexpected whitespace";

  // Split on `.` but keep bracketed segments intact. A naive split
  // works because our bracket syntax does not contain literal `.`.
  const segments = path.split(".");
  for (let i = 0; i < segments.length; i++) {
    const seg = segments[i];
    if (!seg) return "Empty segment";
    if (!PATH_SEGMENT_REGEX.test(seg)) {
      return `Invalid segment "${seg}"`;
    }
  }
  return null;
}

/**
 * Extracts every `{{ … }}` token from a string. Ignores braces that
 * are not part of a complete expression (mismatched, nested, empty).
 *
 * Does NOT validate the paths — see `validateExpression` for that.
 */
export function parseExpression(input: string): ExpressionToken[] {
  const tokens: ExpressionToken[] = [];
  if (!input) return tokens;

  // Reset regex state (it is module-level with the `g` flag).
  EXPRESSION_REGEX.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = EXPRESSION_REGEX.exec(input)) !== null) {
    tokens.push({
      raw: match[0],
      path: match[1].trim(),
      start: match.index,
      end: match.index + match[0].length,
    });
  }
  return tokens;
}

/**
 * Full validation: checks brace balance, extracts tokens, and
 * validates each path against the allowed grammar.
 */
export function validateExpression(input: string): ExpressionValidation {
  if (!input) return { valid: true, tokens: [] };

  // Check for stray braces that are not part of a valid expression.
  const openCount = (input.match(/\{\{/g) ?? []).length;
  const closeCount = (input.match(/\}\}/g) ?? []).length;
  if (openCount !== closeCount) {
    return {
      valid: false,
      tokens: [],
      error: "Unbalanced {{ }} braces",
    };
  }

  const tokens = parseExpression(input);
  if (tokens.length !== openCount) {
    return {
      valid: false,
      tokens,
      error: "Malformed expression — each {{ must contain a path }}",
    };
  }

  for (const token of tokens) {
    const pathError = validatePath(token.path);
    if (pathError) {
      return {
        valid: false,
        tokens,
        error: `${pathError} in ${token.raw}`,
      };
    }
  }

  return { valid: true, tokens };
}

/**
 * True when the string contains at least one `{{ … }}` expression.
 * Used by the UI to show an expression badge on the field.
 */
export function hasExpression(input: string): boolean {
  return parseExpression(input).length > 0;
}
