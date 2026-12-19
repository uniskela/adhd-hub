import assert from "node:assert/strict";
import { clipUtf16 } from "../../src/adhd_hub/ui/js/text-limit.mjs";

const KEY = "\u{1F511}";
const wellFormed = (s) => !/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(s);

// A pair that would be cut in half is dropped completely.
const cut = clipUtf16("a".repeat(79) + KEY + "!", 80);
assert.equal(cut, "a".repeat(79));
assert.ok(wellFormed(cut));

// A pair that fits exactly stays whole.
assert.equal(clipUtf16("a".repeat(78) + KEY + "!", 80), "a".repeat(78) + KEY);

// Short, empty and missing input.
assert.equal(clipUtf16("short", 80), "short");
assert.equal(clipUtf16("", 80), "");
assert.equal(clipUtf16(null, 80), "");
assert.equal(clipUtf16(undefined, 80), "");

// Plain text is cut to exactly max units.
assert.equal(clipUtf16("a".repeat(200), 80).length, 80);

console.log("text_limit_smoke: ok");
