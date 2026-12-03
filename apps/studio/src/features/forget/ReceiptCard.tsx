import {
  AlertTriangle,
  CheckCircle2,
  MessageSquare,
  RotateCcw,
  XCircle,
} from "lucide-react";
import type { ForgetResult } from "@/api/types";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { cn } from "@/lib/utils";
import {
  allChecksPassed,
  checkRows,
  receiptRows,
  type CheckStatus,
} from "./forgetHelpers";

export interface ReceiptCardProps {
  result: ForgetResult;
  sessionReady?: boolean;
  onRetry?: () => void;
  onAskAgain: () => void;
}

function statusLabel(status: CheckStatus): string {
  if (status === "passed") {
    return "Passed";
  }
  if (status === "failed") {
    return "Failed";
  }
  return "Not verified";
}

export function ReceiptCard({
  result,
  sessionReady = true,
  onRetry,
  onAskAgain,
}: ReceiptCardProps) {
  const rows = checkRows(result.checks);
  const receipt = receiptRows(result);
  const allPassed = allChecksPassed(rows);
  const chatNotCleared = !result.checks.chat_history_cleared;

  return (
    <div className="space-y-4">
      <Alert variant={allPassed ? "default" : "destructive"} role="status">
        <div className="flex items-start gap-2.5">
          {allPassed ? (
            <CheckCircle2
              aria-hidden="true"
              className="mt-0.5 size-4 shrink-0 text-emerald-700"
            />
          ) : (
            <XCircle
              aria-hidden="true"
              className="mt-0.5 size-4 shrink-0 text-destructive"
            />
          )}
          <div className="space-y-1">
            <AlertTitle>
              {allPassed
                ? "Memory and chat history erased"
                : chatNotCleared
                  ? "Not complete: a chat history could not be cleared"
                  : "Erasure incomplete or not fully verified"}
            </AlertTitle>
            <AlertDescription>
              {allPassed
                ? sessionReady
                  ? "Every after-erasure check passed. A fresh chat session is ready."
                  : "Every after-erasure check passed. Start a fresh chat session above before chatting again."
                : chatNotCleared
                  ? "At least one chat session still holds its history, so the assistant could read it back. Try again: erasing is safe to repeat."
                  : "One or more after-erasure checks failed or could not be verified. Review the observed values below and try again if needed."}
            </AlertDescription>
          </div>
        </div>
      </Alert>

      <Card>
        <CardHeader>
          <CardTitle>Erasure receipt</CardTitle>
          <CardDescription>
            Content-free counts reported by the memory engine and chat service.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <section aria-label="Erasure receipt">
            <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3">
              {receipt.map((item) => (
                <div
                  key={item.id}
                  className={cn(
                    "rounded-lg border px-3 py-2",
                    item.alert
                      ? "border-destructive/40 bg-destructive/10 text-destructive"
                      : "border-border bg-muted/20",
                  )}
                >
                  <dt
                    className={cn(
                      "text-xs",
                      item.alert ? "text-destructive" : "text-muted-foreground",
                    )}
                  >
                    {item.label}
                  </dt>
                  <dd
                    data-testid={`receipt-${item.id}`}
                    className={cn(
                      "mt-1 font-mono text-lg font-semibold",
                      item.alert ? "text-destructive" : "text-foreground",
                    )}
                  >
                    {item.value}
                  </dd>
                </div>
              ))}
            </dl>
          </section>

          <p className="font-mono text-xs text-muted-foreground">
            Request ID: {result.request_id}
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>After-erasure checks</CardTitle>
          <CardDescription>
            Each check shows the value observed after erasure ran.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <section aria-label="After-erasure checks">
            <ul className="space-y-2">
              {rows.map((row) => {
                const isFailed = row.status === "failed";
                const isUnverified = row.status === "unverified";
                return (
                  <li
                    key={row.id}
                    data-testid={`check-${row.id}`}
                    data-status={row.status}
                    className={cn(
                      "flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2.5 text-sm",
                      isFailed || isUnverified
                        ? "border-destructive/40 bg-destructive/10 text-destructive"
                        : "border-emerald-200 bg-emerald-50/60 text-foreground",
                    )}
                  >
                    <div className="flex items-center gap-2">
                      {row.status === "passed" ? (
                        <CheckCircle2
                          aria-hidden="true"
                          className="size-4 shrink-0 text-emerald-700"
                        />
                      ) : row.status === "failed" ? (
                        <XCircle
                          aria-hidden="true"
                          className="size-4 shrink-0 text-destructive"
                        />
                      ) : (
                        <AlertTriangle
                          aria-hidden="true"
                          className="size-4 shrink-0 text-destructive"
                        />
                      )}
                      <span className="font-medium">{row.label}</span>
                    </div>

                    <div className="flex items-center gap-2">
                      <code
                        className={cn(
                          "rounded px-1.5 py-0.5 font-mono text-xs",
                          isFailed || isUnverified
                            ? "bg-destructive/15 text-destructive"
                            : "bg-background/80 text-foreground",
                        )}
                      >
                        {row.value}
                      </code>
                      <Badge
                        variant={
                          row.status === "passed" ? "outline" : "destructive"
                        }
                        className={
                          row.status === "passed"
                            ? "border-emerald-300 bg-emerald-50 text-emerald-900"
                            : undefined
                        }
                      >
                        {statusLabel(row.status)}
                      </Badge>
                    </div>
                  </li>
                );
              })}
            </ul>
          </section>

          <div className="flex flex-wrap items-center gap-2 pt-1">
            <Button type="button" onClick={onAskAgain} disabled={!sessionReady}>
              <MessageSquare aria-hidden="true" className="size-4" />
              Ask the assistant again
            </Button>
            {!allPassed && onRetry ? (
              <Button type="button" variant="outline" onClick={onRetry}>
                <RotateCcw aria-hidden="true" className="size-4" />
                Try again
              </Button>
            ) : null}
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
