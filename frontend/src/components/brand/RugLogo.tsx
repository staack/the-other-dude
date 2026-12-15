interface RugLogoProps {
  size?: number
  className?: string
}

export function RugLogo({ size = 48, className }: RugLogoProps) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 40 40"
      width={size}
      height={size}
      className={className}
      aria-label="TOD logo"
      role="img"
    >
      <path fill="none" stroke="currentColor" strokeWidth="2.8" d="M20 2 38 20 20 38 2 20Z M20 9 31 20 20 31 9 20Z"/>
      <path fill="currentColor" d="m20 13 2.7 4.3L27 20l-4.3 2.7L20 27l-2.7-4.3L13 20l4.3-2.7z"/>
    </svg>
  )
}
