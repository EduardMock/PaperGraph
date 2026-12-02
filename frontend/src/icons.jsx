// Line icons on a 20px grid; they take the text colour.
const P = {
  map: "M4 5.5h5v4H4zM11.5 3.5h4.5v3.5h-4.5zM11.5 12h4.5v4.5h-4.5zM9 7.5l2.5-2M9 8l2.5 5.5",
  balance: "M4 5h9M4 10h12M4 15h6",
  refs: "M5 3.5h8.5a1.5 1.5 0 0 1 1.5 1.5v11.5H6.5A1.5 1.5 0 0 1 5 15V3.5zM5 15a1.5 1.5 0 0 1 1.5-1.5H15M8 7h4M8 10h4",
  vault: "M5.5 3.5h6l3 3v10h-9zM11.5 3.5v3h3M8 10.5h4M8 13.5h4",
  search: "M9 14.5a5.5 5.5 0 1 1 0-11 5.5 5.5 0 0 1 0 11zM13 13l3.5 3.5",
  sun: "M10 13.2a3.2 3.2 0 1 0 0-6.4 3.2 3.2 0 0 0 0 6.4zM10 2.5v1.8M10 15.7v1.8M2.5 10h1.8M15.7 10h1.8M4.7 4.7l1.3 1.3M14 14l1.3 1.3M15.3 4.7 14 6M6 14l-1.3 1.3",
  moon: "M15.5 11.6A6 6 0 0 1 8.4 4.5a6 6 0 1 0 7.1 7.1z",
  close: "M5 5l10 10M15 5 5 15",
  caret: "M7 8l3 3 3-3",
  link: "M8.5 11.5l3-3M7 9.5 5.6 11a2.5 2.5 0 0 0 3.5 3.5L10.5 13M13 10.5 14.4 9a2.5 2.5 0 0 0-3.5-3.5L9.5 7",
  images: "M3.5 5h13v10h-13zM3.5 12.5l3.5-3 3 2.5 2.5-2 4 3.5M13 8.2h.01",
  external: "M8 5H5v10h10v-3M11 4.5h4.5V9M15.5 4.5 9.5 10.5",
  plus: "M10 4.5v11M4.5 10h11",
  check: "M4.5 10.5l3.5 3.5 7.5-8",
  back: "M11.5 5 6.5 10l5 5",
  fold: "M5 7.5l5-4 5 4M5 12.5l5 4 5-4",
  pdf: "M5.5 3.5h6l3 3v10h-9zM11.5 3.5v3h3M8 12.5h4",
  panel: "M3.5 4.5h13v11h-13zM12.5 4.5v11",
  tree: "M3.5 4.5h13v11h-13zM7.5 4.5v11",
  graph: "M6 6.6a1.8 1.8 0 1 0 0-3.6 1.8 1.8 0 0 0 0 3.6zM14.6 9.2a1.8 1.8 0 1 0 0-3.6 1.8 1.8 0 0 0 0 3.6zM8 17a1.8 1.8 0 1 0 0-3.6 1.8 1.8 0 0 0 0 3.6zM7.7 5.3l5.2 1.6M6.3 6.6l1.3 6.8M13.6 8.9l-4.4 5",
  outline: "M4 5h2.5M9 5h7M4 10h2.5M9 10h7M4 15h2.5M9 15h7",
};

export function Icon({ name, size = 18 }) {
  return (
    <svg className="icon" width={size} height={size} viewBox="0 0 20 20" fill="none" stroke="currentColor"
      strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={P[name]} />
    </svg>
  );
}

export function Logo({ size = 30 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" role="img" aria-label="PaperGraph">
      <rect width="32" height="32" rx="7.5" fill="var(--logo-bg)" />
      <path d="M11 24.5V8l11 4.5L11 17" fill="none" stroke="var(--logo-fg)" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" />
      <circle cx="11" cy="24.5" r="2.5" fill="var(--logo-fg)" />
      <circle cx="11" cy="8" r="2.5" fill="var(--logo-fg)" />
      <circle cx="11" cy="17" r="2.5" fill="var(--logo-fg)" />
      <circle cx="22" cy="12.5" r="3.1" fill="var(--accent)" />
    </svg>
  );
}
