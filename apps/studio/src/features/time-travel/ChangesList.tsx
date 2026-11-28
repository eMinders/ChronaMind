import type { ChangesView } from "@/api/types";
import { EmptyState } from "@/components/EmptyState";
import { MemoryItemRow } from "@/components/MemoryItemRow";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import { formatLocalInstant } from "./timeInstant";

type Outcome = ChangesView["changes"][number]["outcome"];

const OUTCOME_STYLE: Record<Outcome, string> = {
  added: "border-emerald-300 bg-emerald-50 text-emerald-900",
  removed: "border-rose-300 bg-rose-50 text-rose-900",
  changed: "border-amber-300 bg-amber-50 text-amber-950",
};

export interface ChangesListProps {
  changesView: ChangesView;
  onOpen: (id: string) => void;
}

export function ChangesList({ changesView, onOpen }: ChangesListProps) {
  const { changes, start, end } = changesView;

  return (
    <div className="space-y-3">
      <p className="text-xs text-muted-foreground">
        Window: {formatLocalInstant(start)} to {formatLocalInstant(end)}
      </p>

      {changes.length === 0 ? (
        <EmptyState text="No changes between that time and now." />
      ) : (
        <ul className="space-y-3">
          {changes.map((change, index) => {
            const hasBoth =
              change.previous.length > 0 && change.current.length > 0;
            return (
              <li
                key={`${change.outcome}-${change.previous.map((item) => item.id).join(",")}-${change.current.map((item) => item.id).join(",")}-${index}`}
                className="space-y-3 rounded-lg border border-border bg-card p-3"
              >
                <div className="flex items-center gap-2">
                  <Badge
                    variant="outline"
                    data-outcome={change.outcome}
                    className={cn(OUTCOME_STYLE[change.outcome])}
                  >
                    {change.outcome}
                  </Badge>
                </div>

                <div className={cn("grid gap-3", hasBoth && "md:grid-cols-2")}>
                  {change.previous.length > 0 ? (
                    <div className="space-y-1.5">
                      <p className="text-xs font-medium text-muted-foreground">
                        Before
                      </p>
                      <div className="flex flex-col gap-2">
                        {change.previous.map((item) => (
                          <MemoryItemRow
                            key={item.id}
                            item={item}
                            onOpen={onOpen}
                          />
                        ))}
                      </div>
                    </div>
                  ) : null}

                  {change.current.length > 0 ? (
                    <div className="space-y-1.5">
                      <p className="text-xs font-medium text-muted-foreground">
                        Now
                      </p>
                      <div className="flex flex-col gap-2">
                        {change.current.map((item) => (
                          <MemoryItemRow
                            key={item.id}
                            item={item}
                            onOpen={onOpen}
                          />
                        ))}
                      </div>
                    </div>
                  ) : null}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
