import type { ChangesView, MemoryItem } from "@/api/types";
import { EmptyState } from "@/components/EmptyState";
import { MemoryItemRow } from "@/components/MemoryItemRow";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import { splitChanges, type Change } from "./splitChanges";
import { formatLocalInstant } from "./timeInstant";

type Outcome = Change["outcome"];

const OUTCOME_STYLE: Record<Outcome, string> = {
  added: "border-emerald-300 bg-emerald-50 text-emerald-900",
  removed: "border-rose-300 bg-rose-50 text-rose-900",
  changed: "border-amber-300 bg-amber-50 text-amber-950",
};

export interface ChangesListProps {
  changesView: ChangesView;
  onOpen: (id: string) => void;
}

function changeKey(change: Change, index: number): string {
  const ids = (items: MemoryItem[]) => items.map((item) => item.id).join(",");
  return `${change.outcome}-${ids(change.previous)}-${ids(change.current)}-${index}`;
}

function ChangeCard({
  change,
  onOpen,
}: {
  change: Change;
  onOpen: (id: string) => void;
}) {
  const hasBoth = change.previous.length > 0 && change.current.length > 0;
  return (
    <li className="space-y-3 rounded-lg border border-border bg-card p-3">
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
            <p className="text-xs font-medium text-muted-foreground">Before</p>
            <div className="flex flex-col gap-2">
              {change.previous.map((item) => (
                <MemoryItemRow key={item.id} item={item} onOpen={onOpen} />
              ))}
            </div>
          </div>
        ) : null}

        {change.current.length > 0 ? (
          <div className="space-y-1.5">
            <p className="text-xs font-medium text-muted-foreground">Now</p>
            <div className="flex flex-col gap-2">
              {change.current.map((item) => (
                <MemoryItemRow key={item.id} item={item} onOpen={onOpen} />
              ))}
            </div>
          </div>
        ) : null}
      </div>
    </li>
  );
}

export function ChangesList({ changesView, onOpen }: ChangesListProps) {
  const { changes, start, end } = changesView;
  const { beliefs, conversation } = splitChanges(changes);

  return (
    <div className="space-y-3">
      <p className="text-xs text-muted-foreground">
        Window: {formatLocalInstant(start)} to {formatLocalInstant(end)}
      </p>

      {changes.length === 0 ? (
        <EmptyState text="No changes between that time and now." />
      ) : beliefs.length === 0 ? (
        <EmptyState text="No belief changes between that time and now." />
      ) : (
        <ul data-testid="belief-changes" className="space-y-3">
          {beliefs.map((change, index) => (
            <ChangeCard
              key={changeKey(change, index)}
              change={change}
              onOpen={onOpen}
            />
          ))}
        </ul>
      )}

      {conversation.length > 0 ? (
        <details
          data-testid="changes-conversation-record"
          className="rounded-md border border-border bg-muted/25 p-3"
        >
          <summary className="cursor-pointer list-item text-sm font-semibold tracking-tight text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2">
            Conversation record ({conversation.length})
          </summary>
          <p className="mt-1.5 text-xs text-muted-foreground">
            Verbatim turns recorded in this window. A record of what was said,
            not facts.
          </p>
          <ul className="mt-3 space-y-3">
            {conversation.map((change, index) => (
              <ChangeCard
                key={changeKey(change, index)}
                change={change}
                onOpen={onOpen}
              />
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}
