/** The app's mark: a cut stone seen from above, with a few facets in different gem colours. */
export function GemMark({ className }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 48 48" aria-hidden="true">
      <polygon points="24,3 40,12 40,30 24,45 8,30 8,12" fill="#8b4fd6" />
      <polygon points="24,3 40,12 24,21 8,12" fill="#c7a6f2" />
      <polygon points="8,12 24,21 24,45 8,30" fill="#2f62d8" />
      <polygon points="40,12 40,30 24,45 24,21" fill="#d6254d" />
      <polygon points="24,21 40,30 24,45" fill="#f08a00" opacity="0.9" />
      <polygon points="24,3 40,12 24,21 8,12" fill="none" stroke="#fff" strokeOpacity="0.55" strokeWidth="1" />
    </svg>
  )
}
