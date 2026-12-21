/** Line icons on a 24-unit grid, always decorative: the text beside them is the name. */
const PATHS = {
  globe: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18",
  contrast: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 3v18M12 7h4.5M12 11h8M12 15h7M12 19h3",
  mic: "M9 4h6v9H9zM5 11v2a7 7 0 0 0 14 0v-2M12 20v2",
  micOff: "M9 9v4h5M15 11V4H9v1M5 11v2a7 7 0 0 0 11 5.7M19 11v2M12 20v2M3 3l18 18",
  phone:
    "M5 4h4l2 5-2.5 1.5a11 11 0 0 0 5 5L15 13l5 2v4a1 1 0 0 1-1 1A15 15 0 0 1 4 5a1 1 0 0 1 1-1Z",
  computer: "M3 5h18v11H3zM8 20h8M12 16v4",
  people:
    "M9 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM3 19c0-3 2.5-5 6-5s6 2 6 5M16 5.5a3 3 0 0 1 0 5M18 14.5c2 .7 3 2.3 3 4.5",
  list: "M4 6h16M4 12h16M4 18h10",
  sliders: "M4 8h9M17 8h3M4 16h3M11 16h9M13 5.5v5h4v-5zM7 13.5v5h4v-5z",
  help: "M9 9a3 3 0 1 1 4.5 2.6c-1 .6-1.5 1.2-1.5 2.4M12 17v.5M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z",
  signOut: "M14 4H5v16h9M10 12h11M17 8l4 4-4 4",
  speak: "M4 9v6h4l5 4V5L8 9zM16.5 8.5a5 5 0 0 1 0 7M19 6a9 9 0 0 1 0 12",
  stop: "M6 6h12v12H6z",
  warning: "M12 4 2.5 20h19zM12 10v4M12 17v.5",
  info: "M12 11v6M12 7v.5M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z",
  check: "m5 12 5 5 9-10",
  eye: "M2 12s4-7 10-7 10 7 10 7-4 7-10 7-10-7-10-7ZM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z",
  eyeOff:
    "M4 5l16 15M9.5 5.4A10 10 0 0 1 12 5c6 0 10 7 10 7a18 18 0 0 1-3.4 4M6 7.5A18 18 0 0 0 2 12s4 7 10 7a10 10 0 0 0 4-.8",
  calendar: "M4 6h16v14H4zM4 10h16M8 3v5M16 3v5",
  trash: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5",
  down: "M12 5v14M6 13l6 6 6-6",
  back: "M19 12H5M11 6l-6 6 6 6",
  chart: "M4 4v16h16M8 16l4-5 3 3 5-7",
  refresh: "M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7",
} as const;

export type IconName = keyof typeof PATHS;

export function Icon({ name }: { name: IconName }) {
  return (
    <svg
      className="icon"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="square"
      aria-hidden="true"
    >
      <path d={PATHS[name]} />
    </svg>
  );
}
