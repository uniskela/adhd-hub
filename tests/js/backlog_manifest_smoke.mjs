import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import {
  createConfirmationSnapshot,
  renderPreviewSummary,
  submittedActionMatchesSnapshot,
} from "../../src/adhd_hub/ui/js/backlog-core.js";

const fixtures = JSON.parse(readFileSync(new URL(
  "../fixtures/backlog/approval-manifests-v1.json", import.meta.url,
), "utf8"));

function ordered(value) {
  if (Array.isArray(value)) return value.map(ordered);
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.keys(value).sort((a, b) => Number(a > b) - Number(a < b)).map((key) => [key, ordered(value[key])]));
  }
  return value;
}

const packed = (value) => JSON.stringify(ordered(value)).replace(
  /[\u007f-\uffff]/g, (char) => String.raw`\u${char.codePointAt(0).toString(16).padStart(4, "0")}`,
);
function signed(data) {
  const { schema_version, approval_hash, ...manifest } = data;
  return { schema_version, approval_hash: createHash("sha256").update(packed(manifest)).digest("hex"), ...manifest };
}

const context = (preview) => ({
  projectSlug: preview.project_slug,
  planId: preview.plan_id,
  planVersion: preview.version,
  phase: preview.phase,
  scanId: preview.scan_id,
  policyHash: preview.policy_hash,
  refreshReason: preview.refresh_reason,
  issueNumbers: preview.items.map((item) => item.number),
});
const action = (data) => {
  const { schema_version, approval_hash, ...manifest } = data;
  return {
    id: "1234567890abcdef1234567890abcdef",
    kind: manifest.phase === "local" ? "backlog_plan_apply" : "backlog_remote_reconcile",
    status: "pending",
    payload: { approval_hash, manifest },
  };
};
const replace = (data, path, value) => {
  const copy = structuredClone(data);
  const parent = path.slice(0, -1).reduce((node, field) => node[field], copy);
  if (value === undefined) delete parent[path.at(-1)];
  else parent[path.at(-1)] = value;
  return copy;
};
function changes(value, path = []) {
  if (Array.isArray(value)) {
    return [[path, [...value, value[0] ?? "unexpected"]], ...value.flatMap((item, index) => changes(item, [...path, index]))];
  }
  if (value && typeof value === "object") {
    return Object.entries(value).flatMap(([key, item]) => changes(item, [...path, key]));
  }
  let replacement = value === null ? "changed" : value + "-changed";
  if (typeof value === "boolean") replacement = !value;
  if (typeof value === "number") replacement = value + 1;
  return [[path, replacement]];
}

const invalid = [
  [["approval_hash"], true], [["approval_hash"], 1], [["approval_hash"], null],
  [["approval_hash"], "xyz"], [["approval_hash"], "a".repeat(64) + "\n"],
  ...[undefined, null, {}, "items", []].map((value) => [["items"], value]),
  ...[null, 0, -1, 7.5, "7", Number.MAX_SAFE_INTEGER + 1].map((value) => [["items", 0, "number"], value]),
  [["repository"], null], [["repository", "provider"], "gitlab"], [["repository", "host"], "https://example.org"],
  [["repository_id"], 123], [["repository", "owner"], ""], [["repository", "repo"], ".."],
  [["repository", "host"], "git.test:"], [["repository", "repo"], "board\n"],
  [["items", 0, "identity"], null], [["items", 0, "identity", "number"], "7"],
  [["phase"], "unknown"],
];

let assertions = 0;
for (const [provider, phases] of Object.entries(fixtures)) {
  for (const [scenario, preview] of Object.entries(phases)) {
    const phase = preview.phase;
    const ctx = context(preview);
    const snap = createConfirmationSnapshot({ ...ctx, preview });
    assert(snap, `${provider} ${scenario} backend preview accepted`);
    assert(submittedActionMatchesSnapshot(action(preview), snap));
    assert(submittedActionMatchesSnapshot(action(ordered(preview)), snap), "JSON object key order is immaterial");
    assert(!submittedActionMatchesSnapshot({ ...action(preview), kind: "backlog_remote_reopen" }, snap));
    assert(!submittedActionMatchesSnapshot({ ...action(preview), status: "approved" }, snap));
    assert(!submittedActionMatchesSnapshot({ ...action(preview), id: null }, snap));

    for (const [path, value] of changes(preview).filter(([path]) => path[0] !== "schema_version")) {
      const changed = replace(preview, path, value);
      assert(!createConfirmationSnapshot({ ...ctx, preview: changed }), `same-hash preview ${provider}:${phase}:${path}`);
      assert(!submittedActionMatchesSnapshot(action(changed), snap), `same-hash submit ${provider}:${phase}:${path}`);
      assertions += 2;
    }

    const shapeCases = phase === "local" ? [
      [["items", 0, "disposition"], "skip"], [["items", 0, "disposition"], "unknown"],
      [["items", 0, "create"], "true"], [["items", 0, "thread_id"], "bad/id"],
      [["items", 0, "root"], 900], [["items", 0, "fields", "title"], 7],
      [["items", 0, "flags"], ["unknown"]], [["items", 0, "revision"], undefined],
    ] : [
      ...["expected_close_count", "expected_comment_count", "expected_reopen_count"].flatMap((key) =>
        [-1, 1.5, "1", null, undefined, 2].map((value) => [[key], value])),
      [["items", 0, "writes"], ["close", "close"]], [["items", 0, "writes"], ["delete"]],
      [["items", 0, "writes"], null], [["items", 0, "close_reason"], "completed"],
      [["items", 0, "comment"], preview.items[0].comment === null ? "unexpected" : null], [["items", 0, "label_id"], undefined],
      [["items", 0, "local_operation_id"], ""], [["items", 0, "baseline"], null],
    ];
    for (const [path, value] of [...invalid, ...shapeCases, [["items"], [...preview.items, ...preview.items]]]) {
      const malformed = replace(preview, path, value);
      const candidate = path[0] === "approval_hash" ? malformed : signed(malformed);
      assert(!createConfirmationSnapshot({ ...ctx, preview: candidate }), `malformed ${provider}:${phase}:${path.join(".")}=${JSON.stringify(value)}`);
      assert(!submittedActionMatchesSnapshot(action(candidate), snap));
      assertions += 2;
    }
    const source = structuredClone(preview);
    const immutable = createConfirmationSnapshot({ ...ctx, preview: source });
    source.items[0].identity.owner = "mutated";
    assert(submittedActionMatchesSnapshot(action(preview), immutable), "snapshot must be detached from input");
    assert(Object.isFrozen(immutable.manifest.items[0].identity), "nested identity is immutable");
  }
}
const unicode = structuredClone(fixtures.github.local);
unicode.items[0].fields.goal = "Réviser 🧑‍💻 \u007f";
unicode.items[0].fields.next_steps = ["First", "Second"];
const unicodePreview = signed(unicode);
const unicodeSnapshot = createConfirmationSnapshot({ ...context(unicodePreview), preview: unicodePreview });
assert(unicodeSnapshot, "canonical SHA-256 handles non-ASCII strings");
const reordered = structuredClone(unicodePreview);
reordered.items[0].fields.next_steps.reverse();
assert(!submittedActionMatchesSnapshot(action(reordered), unicodeSnapshot), "array ordering remains part of the approval");

const notice = "Closing sets the GitHub status to Not planned. Reopening sets the GitHub status to Backlog.";
const disclosed = signed({ ...fixtures.github.remote, github_status_notice: notice });
const disclosedSnapshot = createConfirmationSnapshot({ ...context(disclosed), preview: disclosed });
assert(disclosedSnapshot && submittedActionMatchesSnapshot(action(disclosed), disclosedSnapshot));
assert(renderPreviewSummary(disclosedSnapshot.manifest, "remote").includes(notice));
for (const value of [undefined, "Different status disclosure", null]) {
  const tampered = replace(disclosed, ["github_status_notice"], value);
  assert(!createConfirmationSnapshot({ ...context(disclosed), preview: tampered }));
  assert(!submittedActionMatchesSnapshot(action(tampered), disclosedSnapshot));
  assertions += 2;
}
const wrongProvider = signed({ ...fixtures.gitea.remote, github_status_notice: notice });
assert(!createConfirmationSnapshot({ ...context(wrongProvider), preview: wrongProvider }));
console.log(`backlog_manifest_smoke: ok (${assertions} mutation assertions)`);
