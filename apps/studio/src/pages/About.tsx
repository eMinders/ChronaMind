import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { ArchitectureDiagram } from "@/content/ArchitectureDiagram";
import {
  NOT_CONFIRMATORY,
  NOT_YET_BUILT,
  RESULTS,
  STATUS_LEGEND,
  type Status,
} from "@/content/evidence";

const STATUS_BADGE_CLASS: Record<Status, string> = {
  Implemented: "border-emerald-300 bg-emerald-50 text-emerald-900",
  Partial: "border-sky-300 bg-sky-50 text-sky-900",
  Planned: "border-amber-300 bg-amber-50 text-amber-950",
  "Research design": "border-slate-300 bg-slate-100 text-slate-900",
};

export function About() {
  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-6">
      <header className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">
          Evidence and status
        </h1>
        <p className="text-sm text-muted-foreground">
          Architecture, status definitions, development-split measurements, and
          planned work for ChronaMind. Every entry cites SHOWCASE.md.
        </p>
      </header>

      <section aria-labelledby="architecture-heading">
        <Card>
          <CardHeader>
            <CardTitle id="architecture-heading">System architecture</CardTitle>
            <CardDescription>
              Tier A and the FastAPI agent are implemented. Tier B cognition and
              the Personal Digital Twin are planned and drawn with dashed
              borders.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            <ArchitectureDiagram />
            <p className="text-xs text-muted-foreground">
              Tier B calls only the public API on the engine host and has no
              direct database access. Source: SHOWCASE.md §4.
            </p>
          </CardContent>
        </Card>
      </section>

      <section aria-labelledby="status-legend-heading">
        <Card>
          <CardHeader>
            <CardTitle id="status-legend-heading">Status legend</CardTitle>
            <CardDescription>
              Status labels used across the project, written in plain words.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <dl className="grid gap-3 sm:grid-cols-2">
              {STATUS_LEGEND.map((entry) => (
                <div
                  key={entry.status}
                  className="flex flex-col gap-1.5 rounded-md border border-border bg-muted/20 p-3"
                >
                  <dt className="flex items-center justify-between gap-2">
                    <Badge
                      variant="outline"
                      className={STATUS_BADGE_CLASS[entry.status]}
                    >
                      {entry.status}
                    </Badge>
                    <span className="font-mono text-xs text-muted-foreground">
                      {entry.source}
                    </span>
                  </dt>
                  <dd className="text-sm text-foreground">
                    {entry.description}
                  </dd>
                </div>
              ))}
            </dl>
          </CardContent>
        </Card>
      </section>

      <section aria-labelledby="measured-results-heading">
        <Card>
          <CardHeader>
            <CardTitle id="measured-results-heading">
              Measured results
            </CardTitle>
            <CardDescription>
              Every number below matches SHOWCASE.md §8.2 and the cited reports,
              with sample size, split label, and source.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="overflow-x-auto">
              <table
                aria-label="Measured results"
                className="w-full border-collapse text-left text-sm"
              >
                <thead>
                  <tr className="border-b border-border text-xs font-medium text-muted-foreground">
                    <th scope="col" className="py-2 pr-4">
                      Measurement
                    </th>
                    <th scope="col" className="py-2 pr-4">
                      Result
                    </th>
                    <th scope="col" className="py-2 pr-4">
                      N
                    </th>
                    <th scope="col" className="py-2 pr-4">
                      Split
                    </th>
                    <th scope="col" className="py-2">
                      Source
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {RESULTS.map((row) => (
                    <tr key={row.measurement} className="align-top">
                      <th
                        scope="row"
                        className="py-3 pr-4 font-medium text-foreground"
                      >
                        {row.measurement}
                      </th>
                      <td className="py-3 pr-4 text-foreground">
                        {row.result}
                      </td>
                      <td className="py-3 pr-4 whitespace-nowrap text-foreground">
                        {row.n}
                      </td>
                      <td className="py-3 pr-4">
                        <Badge variant="outline">{row.split}</Badge>
                      </td>
                      <td className="py-3 font-mono text-xs text-muted-foreground">
                        {row.source}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <Alert variant="warning">
              <AlertTitle>{NOT_CONFIRMATORY}</AlertTitle>
              <AlertDescription>
                All figures above are development-split or engineering
                measurements. Confirmatory runs wait for the frozen test splits
                after gate G-TS. Source: SHOWCASE.md §8.2 and §13.
              </AlertDescription>
            </Alert>
          </CardContent>
        </Card>
      </section>

      <section aria-labelledby="not-yet-built-heading">
        <Card>
          <CardHeader>
            <CardTitle id="not-yet-built-heading">Not yet built</CardTitle>
            <CardDescription>
              Planned waves W4 through W8 from SHOWCASE.md §10.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <ul className="divide-y divide-border">
              {NOT_YET_BUILT.map((item) => (
                <li
                  key={item.wave}
                  className="flex flex-col gap-1 py-3 first:pt-0 last:pb-0 sm:flex-row sm:items-baseline sm:justify-between sm:gap-4"
                >
                  <div className="min-w-0 text-sm">
                    <span className="mr-2 font-mono font-semibold text-foreground">
                      {item.wave}
                    </span>
                    <span className="font-medium text-foreground">
                      {item.title}.
                    </span>{" "}
                    <span className="text-muted-foreground">
                      {item.summary}
                    </span>
                  </div>
                  <div className="flex shrink-0 items-center gap-2">
                    <Badge
                      variant="outline"
                      className={STATUS_BADGE_CLASS[item.status]}
                    >
                      {item.status}
                    </Badge>
                    <span className="font-mono text-xs text-muted-foreground">
                      {item.source}
                    </span>
                  </div>
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      </section>
    </div>
  );
}
