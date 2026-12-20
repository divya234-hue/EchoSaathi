import { ApiError } from "./api";
import type { Messages } from "./i18n/types";

/** A sentence for any failure, in the page's language. Server text is English only. */
export function errorText(error: unknown, m: Messages): string {
  const code = error instanceof ApiError ? error.code : "unknown";
  return code in m.errors ? m.errors[code as keyof Messages["errors"]] : m.errors.unknown;
}
