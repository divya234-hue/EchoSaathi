export type Summary = {
  who: string;
  agreed: string;
  next: string;
  turns: number;
  duration_s: number;
};

export type VoiceMode = "default" | "cloned";

/** Where the audio comes from: the server's microphone, or this phone's. */
export type CallMode = "server" | "talk";

export type ServerMsg =
  | {
      type: "hello";
      models: { stt: string; tts: string };
      mic: boolean;
      /** `talk` means the page captures and plays; the server has no device. */
      mode: CallMode;
      /** Which voice this call starts in (#6). */
      voice: VoiceMode;
      /** Whether the microphone stream is degraded like a phone line (#5). */
      phone_line: boolean;
      /** The older toggle shape (#21); mirrors `voice`. */
      cloned_voice?: boolean;
      /** Whether this server has a cloned voice to switch to. */
      cloned_voice_available?: boolean;
      /** Transcript translation (phase 4). Absent on older servers. */
      translation?: TranslationHello;
    }
  | {
      type: "transcript";
      text: string;
      lang: string | null;
      latency_ms: number;
      /** Names this line in a later `translation`. Absent on older servers. */
      id?: number;
    }
  | { type: "status"; state: "idle" | "listening" | "thinking" | "speaking" }
  | { type: "speak"; text: string; ttfa_ms: number; cached: boolean; lang?: string }
  | {
      type: "suggest";
      /** Reply chips in the caller's language, direct answer first. */
      chips: string[];
      lang: string | null;
    }
  | {
      type: "audio";
      /** Base64 s16le PCM; empty on the final marker. */
      data: string;
      rate: number;
      final?: boolean;
    }
  | { type: "capture"; state: "ready" | "stopped" | "error" }
  /** The speech-to-text connection dropped, came back, or gave up. */
  | { type: "stt"; state: "reconnecting" | "ready" | "failed" }
  | {
      type: "carrier";
      /** A real inbound call is live on this page, or it has ended. */
      state: "live" | "ended";
      /** Masked to the last four digits; a full number never reaches the page. */
      from?: string;
    }
  | ({ type: "summary" } & Summary)
  | { type: "retry" }
  | { type: "voice"; mode: VoiceMode }
  | { type: "phone_line"; enabled: boolean }
  | { type: "cloned_voice"; enabled: boolean }
  /** The page's translation choice as the server applied it. */
  | { type: "translation_state"; enabled: boolean; target: string | null }
  /** One transcript line translated, or why it was not. The original is unchanged. */
  | {
      type: "translation";
      line_id: number;
      status: "ok" | "failed" | "skipped";
      /** Only when `status` is "ok". */
      text: string | null;
      source_lang: string | null;
      target_lang: string;
      cached: boolean;
      reason: TranslationReason | null;
    }
  | { type: "error"; code?: string; message: string };

export type TranslationHello = {
  /** Switched on by the operator, with a provider configured. */
  available: boolean;
  enabled: boolean;
  target: string | null;
  /** Target languages the server accepts; empty when unavailable. */
  languages: string[];
};

export type TranslationReason =
  | "timeout"
  | "breaker_open"
  | "provider"
  | "invalid"
  | "empty"
  | "too_long"
  | "same_language"
  | "unsupported"
  | "unavailable"
  | "busy";

export type ClientMsg =
  /** `id` lets the server ignore a reply it has already spoken. */
  | { type: "reply"; text: string; id?: string }
  | { type: "new_call" }
  | { type: "end_call"; lang?: string }
  | { type: "start_capture" }
  | { type: "set_voice"; mode: VoiceMode }
  | { type: "set_phone_line"; enabled: boolean }
  | { type: "set_cloned_voice"; enabled: boolean }
  /** Optional (phase 4): translate transcripts into `target`; checked by the server. */
  | { type: "set_translation"; enabled: boolean; target?: string | null };

/** One entry of the conversation on screen. */
export type Line = {
  id: number;
  /** `gap` marks where the connection was lost, so missing words are not hidden. */
  who: "caller" | "me" | "gap";
  text: string;
  lang?: string | null;
  latency_ms?: number;
  /** A reply's progress; none once the server reports that it was spoken. */
  state?: "waiting" | "failed" | "unsure";
  /** The server's `transcript.id`. Ids restart with every connection, so `connection` says which. */
  serverId?: number;
  connection?: number;
  /** This line's translation, beside the original; absent when none was asked for. */
  translation?: LineTranslation;
};

/** Where one caller line's translation stands. `text` is set only when `translated`. */
export type LineTranslation = {
  state: "translating" | "translated" | "skipped" | "busy" | "failed" | "unsupported";
  /** The language it was asked for. A result in any other language is not this line's. */
  lang: string;
  text?: string;
  /** Skipped because the line is already in `lang`: nothing to show. */
  same?: boolean;
};
