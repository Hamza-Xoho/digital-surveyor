/** Shared validation utilities. */

/** UK postcode regex — matches formats like "BN1 1AB", "SW1A 2AA", "E1 6AN". */
export const POSTCODE_RE = /^[A-Za-z]{1,2}\d[A-Za-z\d]?\s*\d[A-Za-z]{2}$/

/** Check if a string is a valid UK postcode. */
export function isValidPostcode(value: string): boolean {
  return POSTCODE_RE.test(value.trim())
}
