import { cn } from "@/lib/utils";

export type MetisLogoProps = {
  className?: string;
  size?: number;
};

export function MetisLogo({ className, size = 32 }: MetisLogoProps) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      width={size}
      height={size}
      fill="none"
      viewBox="0 0 32 32"
      className={cn("shrink-0", className)}
    >
      <path
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth="3"
        d="M3 26V6l13 12L29 6v20M3 6l13 20L29 6"
      />
    </svg>
  );
}
