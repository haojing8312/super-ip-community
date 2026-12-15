/** Public help links use the same HTTPS-only policy as tenant branding. */
export function safeHelpUrl(value: string): string {
  if (value.length > 2048 || /[\u0000-\u0020\u007f-\u009f]/.test(value)) return "";
  try {
    const url = new URL(value);
    return url.protocol === "https:" && url.hostname && !url.username && !url.password ? value : "";
  } catch { return ""; }
}
