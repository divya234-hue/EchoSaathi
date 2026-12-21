import type { MascotState } from "../components/peacock";

/**
 * Every user-facing string in the app. One file per locale must implement this
 * shape, so adding a language is a translation file plus one line in locales.ts
 * — no component changes.
 *
 * Deliberately absent: the product name, the wordmark and the app title. Those
 * are brand, not copy, and stay in Devanagari/Latin in every locale.
 */
export type Messages = {
  status: {
    ready: string;
    listening: string;
    thinking: string;
    speaking: string;
    repeat: string;
    noMic: string;
    connecting: string;
    reconnecting: string;
    error: string;
  };
  empty: { title: string; body: string };
  chips: string[];
  quickReplies: string;
  composer: { placeholder: string; send: string; aria: string };
  call: {
    end: string;
    new: string;
    options: string;
    suggested: string;
    lost: string;
    gap: string;
    waiting: string;
    failed: string;
    unsure: string;
    again: string;
    latest: string;
  };
  summary: {
    eyebrow: string;
    agreed: string;
    next: string;
    endedLabel: string;
    endedTitle: string;
    waiting: string;
    missing: string;
    turns: (n: number) => string;
  };
  retry: { main: string; sub: string };
  /** Translation of the other person's words (phase 5). `language` is a display name. */
  translation: {
    toggle: string;
    caption: string;
    into: string;
    waiting: string;
    on: (language: string) => string;
    original: string;
    label: (language: string) => string;
    translating: string;
    busy: string;
    failed: string;
    unsupported: string;
    skipped: string;
  };
  toggles: {
    phoneLine: string;
    phoneLineCaption: string;
    myVoice: string;
    myVoiceCaption: string;
  };
  tour: {
    skip: string;
    next: string;
    start: string;
    steps: { title: string; body: string; state: MascotState }[];
  };
  header: {
    help: string;
    language: string;
    /** Menu label; theme names themselves are product nouns and stay Latin. */
    theme: string;
  };
  mascot: {
    name: string;
    idle: string;
    listening: string;
    speaking: string;
    unsure: string;
  };
  carrier: {
    live: string;
  };
  talk: {
    start: string;
    starting: string;
    hint: string;
    denied: string;
    insecure: string;
    unsupported: string;
    noDevice: string;
    failed: string;
  };
  mic: {
    off: string;
    on: string;
    paused: string;
    replying: string;
    pause: string;
    resume: string;
  };
  nav: {
    label: string;
    call: string;
    live: string;
    metrics: string;
  };
  actions: {
    cancel: string;
    skip: string;
  };
  notices: {
    notSent: string;
    replyBusy: string;
    playback: string;
    speechLost: string;
    speechFailed: string;
    expired: string;
    replaced: string;
    refused: string;
    noClone: string;
    tryAgain: string;
    reconnect: string;
    translationOff: string;
  };
  account: {
    reveal: string;
    since: (date: string) => string;
    menu: string;
    signIn: string;
    register: string;
    email: string;
    password: string;
    passwordHint: string;
    needAccount: string;
    haveAccount: string;
    working: string;
    expired: string;
    signOut: string;
    loading: string;
    unreachable: string;
  };
  /** Keyed by the server's error code; `unknown` covers the rest. */
  errors: {
    missing_email: string;
    missing_password: string;
    invalid_credentials: string;
    email_taken: string;
    invalid_email: string;
    short_password: string;
    wrong_password: string;
    registration_closed: string;
    not_found: string;
    rate_limited: string;
    unreachable: string;
    unknown: string;
  };
  history: {
    dates: string;
    week: string;
    month: string;
    range: (from: number, to: number, of: number) => string;
    emptyHint: string;
    offHint: string;
    start: string;
    title: string;
    conversation: string;
    saved: string;
    transcript: string;
    duration: string;
    search: string;
    from: string;
    to: string;
    clear: string;
    badDates: string;
    found: (n: number) => string;
    noMatch: string;
    deleted: string;
    pages: string;
    page: (n: number, of: number) => string;
    previous: string;
    next: string;
    empty: string;
    on: string;
    off: string;
    openSettings: string;
    more: string;
    delete: string;
    confirmDelete: string;
    caller: string;
    me: string;
    phoneCalls: string;
    talk: string;
    server: string;
    phone: string;
    back: string;
  };
  settings: {
    account: string;
    appearance: string;
    privacy: string;
    sessions: string;
    title: string;
    saveHistory: string;
    saveHistoryNote: string;
    signOutAll: string;
    signOutAllNote: string;
    deleteAccount: string;
    deleteNote: string;
  };
};
