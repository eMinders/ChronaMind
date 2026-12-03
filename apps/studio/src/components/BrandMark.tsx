import { cn } from "@/lib/utils";

/**
 * The ChronaMind monogram: a canvas-ink "C" on the brand cyan with a soft
 * halo. Decorative only (aria-hidden); page headings carry the product name.
 * Sizing comes from the caller (defaults to the header size).
 */
export function BrandMark({ className }: { className?: string }) {
  return (
    <span
      aria-hidden="true"
      data-brand-mark
      className={cn(
        "grid size-8 shrink-0 place-items-center rounded-lg bg-primary text-sm font-semibold text-primary-foreground",
        "shadow-[0_0_18px_-4px] shadow-primary/50",
        className,
      )}
    >
      C
    </span>
  );
}
