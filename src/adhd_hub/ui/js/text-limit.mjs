/**
 * Clip user text to at most `max` UTF-16 code units without leaving half of a
 * surrogate pair at the end (a lone high surrogate is not valid text and
 * cannot be encoded as UTF-8).
 */
export function clipUtf16(text, max) {
  const clipped = String(text ?? "").slice(0, max);
  return /[\uD800-\uDBFF]$/.test(clipped) ? clipped.slice(0, -1) : clipped;
}
