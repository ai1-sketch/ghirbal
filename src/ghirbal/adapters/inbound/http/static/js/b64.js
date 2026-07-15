// Encode raw bytes as base64 with no dependency (ADR-0019). btoa needs a "binary string", so build it
// in 0x8000-byte chunks — String.fromCharCode.apply on a whole multi-MB array would blow the arg limit.

export function bytesToB64(bytes) {
  let binary = "";
  const chunk = 0x8000;
  for (let offset = 0; offset < bytes.length; offset += chunk) {
    binary += String.fromCharCode.apply(null, bytes.subarray(offset, offset + chunk));
  }
  return btoa(binary);
}
