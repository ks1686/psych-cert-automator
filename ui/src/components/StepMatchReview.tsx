import { useState, useCallback, useMemo } from "react";
import { CheckCircle, AlertTriangle, XCircle, Loader2 } from "lucide-react";

import { apiFetch } from "@/api/client";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";

// ── Wire types (mirroring FastAPI schemas) ───────────────────────────────────

export interface AttendanceWire {
  is_eligible: boolean;
  late_join: number;
  early_leave: number;
  gaps: number;
  total_missed: number;
  total_attended: number;
  failure_reason: string | null;
}

export interface MatchEntryWire {
  kind: "success" | "ambiguous" | "not_found";
  qualtrics_name: string;
  zoom_name: string | null;
  confidence: number | null;
  /** True for a partial (below 100%) match that has not been confirmed. */
  needs_review?: boolean;
  candidates: string[] | null;
  attendance: AttendanceWire | null;
  /**
   * Positions in MatchData.ceRequests that belong to this person. Two
   * different people who share a name get separate entries.
   */
  request_indices?: number[];
  email?: string | null;
}

export interface ParticipantSummary {
  name: string;
  first_join: string | null;
  last_leave: string | null;
  total_attended_minutes: number;
  segments_count: number;
}

export interface CERequestSummary {
  name_on_certificate: string;
  email: string | null;
  ce_type: string;
  license_number: string | null;
}

export interface MatchData {
  matches: MatchEntryWire[];
  overrides: Record<string, string>;
  excludedNames: string[];
  zoomParticipants: ParticipantSummary[];
  ceRequests: CERequestSummary[];
  sessionStart: string;
  sessionEnd: string;
  /** Workshop date. The server uses it when the Zoom file has no meeting clock. */
  trainingDate?: string;
  /** Typed session start/end (HH:MM) from Step 1; eligibility uses these. */
  startTime?: string;
  endTime?: string;
  zoomHost: string | null;
  /** Absolute path to the Zoom workbook — used for full-segment attendance. */
  zoomPath: string;
  /** Server notes for the reviewer (for example the meeting ended early). */
  warnings?: string[];
}

// ── Props ───────────────────────────────────────────────────────────────────

interface StepMatchReviewProps {
  onNext: (data: MatchData) => void;
  onBack: () => void;
  initialData: MatchData;
}

// ── Helpers ─────────────────────────────────────────────────────────────────

function confidencePercent(c: number | null): string {
  if (c === null) return "—";
  return `${Math.round(c * 100)}%`;
}

function formatAttendanceMinutes(attendance: AttendanceWire | null): string {
  if (!attendance) return "—";
  return `${attendance.total_attended}m / missed ${attendance.total_missed.toFixed(1)}m`;
}

/** A success below 100% confidence must be confirmed before generating. */
export function matchNeedsReview(match: MatchEntryWire): boolean {
  if (match.kind !== "success") return false;
  if (match.needs_review !== undefined) return match.needs_review;
  return match.confidence !== null && match.confidence < 1;
}

// ── Component ───────────────────────────────────────────────────────────────

function namesLikelySame(a: string, b: string): boolean {
  const norm = (value: string) => value.trim().toLowerCase().replace(/\s+/g, " ");
  const left = norm(a);
  const right = norm(b);
  if (!left || !right) return false;
  return left === right || left.includes(right) || right.includes(left);
}

function initialExcludedNames(data: MatchData): Record<string, boolean> {
  const excluded: Record<string, boolean> = {};
  for (const name of data.excludedNames) {
    excluded[name] = true;
  }
  const host = data.zoomHost;
  if (host) {
    for (const request of data.ceRequests) {
      if (namesLikelySame(host, request.name_on_certificate)) {
        excluded[request.name_on_certificate] = true;
      }
    }
  }
  return excluded;
}

export default function StepMatchReview({
  onNext,
  onBack,
  initialData,
}: StepMatchReviewProps) {
  const [matches, setMatches] = useState<MatchEntryWire[]>(initialData.matches);
  const [overrides, setOverrides] = useState<Record<string, string>>(
    { ...initialData.overrides },
  );
  const [excluded, setExcluded] = useState<Record<string, boolean>>(() =>
    initialExcludedNames(initialData),
  );
  const [isApplying, setIsApplying] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Derive counts for the summary bar
  const summary = useMemo(() => {
    let matched = 0;
    let ambiguous = 0;
    let notFound = 0;
    let ineligible = 0;
    let needsReview = 0;

    for (const m of matches) {
      switch (m.kind) {
        case "success": {
          if (matchNeedsReview(m)) {
            needsReview++;
            break;
          }
          matched++;
          if (m.attendance && !m.attendance.is_eligible) {
            ineligible++;
          }
          break;
        }
        case "ambiguous":
          ambiguous++;
          break;
        case "not_found":
          notFound++;
          break;
      }
    }

    return { matched, ambiguous, notFound, ineligible, needsReview };
  }, [matches]);

  // All Zoom participant names (for not_found dropdown)
  const zoomNames = useMemo(
    () =>
      initialData.zoomParticipants
        .map((p) => p.name)
        .filter((n) => n.length > 0)
        .sort(),
    [initialData.zoomParticipants],
  );

  // ── Handlers ────────────────────────────────────────────────────────────

  const handleSelectionChange = useCallback(
    (qualtricsName: string, zoomName: string) => {
      setOverrides((prev) => {
        if (zoomName === "__skip__") {
          // Remove override for this person
          const next = { ...prev };
          delete next[qualtricsName];
          return next;
        }
        return { ...prev, [qualtricsName]: zoomName };
      });
    },
    [],
  );

  const handleApplyCorrections = useCallback(async () => {
    setIsApplying(true);
    setError(null);

    try {
      const response = await apiFetch("/api/match", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          zoom_path: initialData.zoomPath,
          zoom_participants: initialData.zoomParticipants,
          ce_requests: initialData.ceRequests,
          session_start: initialData.sessionStart || undefined,
          session_end: initialData.sessionEnd || undefined,
          start_time: initialData.startTime || undefined,
          end_time: initialData.endTime || undefined,
          training_date: initialData.trainingDate || undefined,
          overrides:
            Object.keys(overrides).length > 0 ? overrides : undefined,
        }),
      });

      if (!response.ok) {
        const text = await response.text();
        throw new Error(`Server returned ${response.status}: ${text}`);
      }

      const data: { matches: MatchEntryWire[] } = await response.json();
      setMatches(data.matches);
      return data.matches;
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to apply corrections",
      );
      return null;
    } finally {
      setIsApplying(false);
    }
  }, [
    overrides,
    initialData.zoomPath,
    initialData.zoomParticipants,
    initialData.ceRequests,
    initialData.sessionStart,
    initialData.sessionEnd,
    initialData.trainingDate,
    initialData.startTime,
    initialData.endTime,
  ]);

  const buildMatchPayload = useCallback(
    (nextMatches: MatchEntryWire[]): MatchData => ({
      matches: nextMatches,
      overrides,
      excludedNames: Object.keys(excluded).filter((name) => excluded[name]),
      zoomParticipants: initialData.zoomParticipants,
      ceRequests: initialData.ceRequests,
      sessionStart: initialData.sessionStart,
      sessionEnd: initialData.sessionEnd,
      trainingDate: initialData.trainingDate,
      startTime: initialData.startTime,
      endTime: initialData.endTime,
      zoomHost: initialData.zoomHost,
      zoomPath: initialData.zoomPath,
      warnings: initialData.warnings,
    }),
    [overrides, excluded, initialData],
  );

  const handleNext = useCallback(async () => {
    const overrideCount = Object.keys(overrides).length;
    if (overrideCount > 0) {
      const refreshed = await handleApplyCorrections();
      if (refreshed === null) return;
      onNext(buildMatchPayload(refreshed));
      return;
    }
    onNext(buildMatchPayload(matches));
  }, [
    overrides,
    handleApplyCorrections,
    buildMatchPayload,
    matches,
    onNext,
  ]);

  const toggleExcluded = useCallback((qualtricsName: string, checked: boolean) => {
    setExcluded((prev) => ({ ...prev, [qualtricsName]: checked }));
  }, []);

  // ── Render helpers ──────────────────────────────────────────────────────

  function renderStatusBadge(match: MatchEntryWire) {
    switch (match.kind) {
      case "success": {
        if (matchNeedsReview(match)) {
          const confirmed = overrides[match.qualtrics_name] === match.zoom_name;
          return (
            <Badge className="border-transparent bg-amber-100 text-amber-800 dark:bg-amber-900 dark:text-amber-100">
              <AlertTriangle className="mr-1 h-3 w-3" />
              {confirmed ? "Included (pending apply)" : "Needs review"}
            </Badge>
          );
        }
        const isIneligible =
          match.attendance && !match.attendance.is_eligible;
        if (isIneligible) {
          return (
            <Tooltip>
              <TooltipTrigger asChild>
                <span>
                  <Badge className="border-transparent bg-yellow-100 text-yellow-800 dark:bg-yellow-900 dark:text-yellow-100 cursor-help">
                    <AlertTriangle className="mr-1 h-3 w-3" />
                    Matched (Ineligible)
                  </Badge>
                </span>
              </TooltipTrigger>
              <TooltipContent>
                <p className="max-w-xs">
                  {match.attendance?.failure_reason ?? "Does not meet attendance requirements"}
                </p>
              </TooltipContent>
            </Tooltip>
          );
        }
        return (
          <Badge className="border-transparent bg-green-100 text-green-800 dark:bg-green-900 dark:text-green-100">
            <CheckCircle className="mr-1 h-3 w-3" />
            Matched
          </Badge>
        );
      }
      case "ambiguous":
        return (
          <Badge className="border-transparent bg-yellow-100 text-yellow-800 dark:bg-yellow-900 dark:text-yellow-100">
            <AlertTriangle className="mr-1 h-3 w-3" />
            Ambiguous
          </Badge>
        );
      case "not_found":
        return (
          <Badge className="border-transparent bg-red-100 text-red-800 dark:bg-red-900 dark:text-red-100">
            <XCircle className="mr-1 h-3 w-3" />
            Not Found
          </Badge>
        );
    }
  }

  function renderActionCell(match: MatchEntryWire) {
    if (match.kind === "success" && matchNeedsReview(match) && match.zoom_name) {
      const zoomName = match.zoom_name;
      const confirmed = overrides[match.qualtrics_name] === zoomName;
      return (
        <Button
          size="sm"
          variant={confirmed ? "secondary" : "outline"}
          aria-label={`Include ${match.qualtrics_name}`}
          onClick={() =>
            handleSelectionChange(
              match.qualtrics_name,
              confirmed ? "__skip__" : zoomName,
            )
          }
        >
          {confirmed ? "Undo include" : "Include this match"}
        </Button>
      );
    }
    if (match.kind === "success") {
      return (
        <span className="text-sm text-muted-foreground">—</span>
      );
    }

    if (match.kind === "ambiguous" && match.candidates && match.candidates.length > 0) {
      const currentValue =
        overrides[match.qualtrics_name] ?? "";
      return (
        <Select
          value={currentValue}
          onValueChange={(v) =>
            handleSelectionChange(match.qualtrics_name, v)
          }
        >
          <SelectTrigger className="w-[200px]">
            <SelectValue placeholder="Select match..." />
          </SelectTrigger>
          <SelectContent>
            {match.candidates.map((name) => (
              <SelectItem key={name} value={name}>
                {name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      );
    }

    if (match.kind === "not_found") {
      const currentValue =
        overrides[match.qualtrics_name] ?? "";
      return (
        <Select
          value={currentValue}
          onValueChange={(v) =>
            handleSelectionChange(match.qualtrics_name, v)
          }
        >
          <SelectTrigger className="w-[200px]">
            <SelectValue placeholder="Select match..." />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="__skip__">Skip (leave unmatched)</SelectItem>
            {zoomNames.map((name) => (
              <SelectItem key={name} value={name}>
                {name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      );
    }

    return null;
  }

  // ── Render ──────────────────────────────────────────────────────────────

  const overrideCount = Object.keys(overrides).length;

  return (
    <TooltipProvider>
      <Card className="w-full max-w-5xl mx-auto">
        <CardHeader>
          <CardTitle className="text-xl">Review Name Matches</CardTitle>
          <p className="text-sm text-muted-foreground">
            Review the automatic name matching results. Partial matches are
            marked <strong>Needs review</strong> and are left out unless you
            click <strong>Include this match</strong>. Use the dropdowns to
            correct ambiguous or unmatched names, then click{" "}
            <strong>Apply Corrections</strong> to re-run matching.
          </p>
        </CardHeader>

        <CardContent className="space-y-4">
          {/* ── Summary bar ──────────────────────────────────────────── */}
          <div className="flex flex-wrap items-center gap-2 rounded-md border bg-muted/30 p-3 text-sm">
            <Badge variant="secondary" className="border-transparent bg-green-100 text-green-800 dark:bg-green-900 dark:text-green-100">
              {summary.matched} matched
            </Badge>
            <Badge variant="secondary" className="border-transparent bg-yellow-100 text-yellow-800 dark:bg-yellow-900 dark:text-yellow-100">
              {summary.ambiguous} ambiguous
            </Badge>
            <Badge variant="secondary" className="border-transparent bg-red-100 text-red-800 dark:bg-red-900 dark:text-red-100">
              {summary.notFound} not found
            </Badge>
            {summary.needsReview > 0 && (
              <Badge variant="secondary" className="border-transparent bg-amber-100 text-amber-800 dark:bg-amber-900 dark:text-amber-100">
                {summary.needsReview} need review
              </Badge>
            )}
            {summary.ineligible > 0 && (
              <Badge variant="secondary" className="border-transparent bg-yellow-100 text-yellow-800 dark:bg-yellow-900 dark:text-yellow-100">
                {summary.ineligible} ineligible
              </Badge>
            )}
            {overrideCount > 0 && (
              <span className="ml-auto text-muted-foreground">
                {overrideCount} pending correction{overrideCount !== 1 ? "s" : ""}
              </span>
            )}
          </div>

          {/* ── Session window warnings ──────────────────────────────── */}
          {(initialData.warnings ?? []).map((warning) => (
            <div
              key={warning}
              role="status"
              className="flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-100"
            >
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{warning}</span>
            </div>
          ))}

          {/* ── Error banner ─────────────────────────────────────────── */}
          {error && (
            <div className="rounded-md border border-destructive/50 bg-destructive/10 p-3 text-sm text-destructive">
              {error}
            </div>
          )}

          {/* ── Table ────────────────────────────────────────────────── */}
          <div className="rounded-md border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-[90px]">Exclude</TableHead>
                  <TableHead>Qualtrics Name</TableHead>
                  <TableHead>Zoom Name (Matched)</TableHead>
                  <TableHead className="w-[100px]">Confidence</TableHead>
                  <TableHead className="w-[140px]">Status</TableHead>
                  <TableHead className="w-[180px]">Attendance</TableHead>
                  <TableHead className="w-[220px]">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {matches.map((match) => {
                  const isReviewRow = matchNeedsReview(match);
                  const isIneligibleRow =
                    match.kind === "success" &&
                    match.attendance &&
                    !match.attendance.is_eligible;
                  const isExcluded = excluded[match.qualtrics_name] === true;
                  const isHost =
                    initialData.zoomHost !== null &&
                    namesLikelySame(
                      initialData.zoomHost,
                      match.qualtrics_name,
                    );

                  return (
                    <TableRow
                      key={`${match.qualtrics_name}-${(match.request_indices ?? []).join(",")}`}
                      className={
                        isExcluded
                          ? "bg-muted/40 opacity-70"
                          : isReviewRow
                            ? "bg-amber-50 dark:bg-amber-950/30"
                          : isIneligibleRow
                            ? "bg-yellow-50 dark:bg-yellow-950/30"
                            : ""
                      }
                    >
                      <TableCell>
                        <div className="flex items-center gap-2">
                          <Checkbox
                            id={`exclude-${match.qualtrics_name}`}
                            checked={isExcluded}
                            onCheckedChange={(checked) =>
                              toggleExcluded(
                                match.qualtrics_name,
                                checked === true,
                              )
                            }
                          />
                          <Label
                            htmlFor={`exclude-${match.qualtrics_name}`}
                            className="cursor-pointer text-xs font-normal text-muted-foreground"
                          >
                            {isHost ? "Host" : "Skip"}
                          </Label>
                        </div>
                      </TableCell>

                      {/* Qualtrics Name */}
                      <TableCell className="font-medium">
                        {match.qualtrics_name}
                      </TableCell>

                      {/* Zoom Name */}
                      <TableCell>
                        {match.zoom_name ?? (
                          <span className="text-muted-foreground italic">
                            —
                          </span>
                        )}
                      </TableCell>

                      {/* Confidence */}
                      <TableCell>
                        {match.kind === "success" && match.confidence !== null ? (
                          <span className="tabular-nums">
                            {confidencePercent(match.confidence)}
                          </span>
                        ) : (
                          <span className="text-muted-foreground">—</span>
                        )}
                      </TableCell>

                      {/* Status */}
                      <TableCell>{renderStatusBadge(match)}</TableCell>

                      {/* Attendance */}
                      <TableCell>
                        {match.kind === "success" && match.attendance ? (
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <span className="cursor-help text-sm tabular-nums">
                                {match.attendance.is_eligible ? (
                                  <span className="text-green-700 dark:text-green-400">
                                    Eligible ({match.attendance.total_attended}m)
                                  </span>
                                ) : (
                                  <span className="text-yellow-700 dark:text-yellow-400">
                                    Ineligible{" "}
                                    {formatAttendanceMinutes(match.attendance)}
                                  </span>
                                )}
                              </span>
                            </TooltipTrigger>
                            <TooltipContent side="left" className="max-w-xs">
                              <div className="space-y-1 text-xs">
                                <p>
                                  <strong>Late join:</strong>{" "}
                                  {match.attendance.late_join.toFixed(1)}m
                                </p>
                                <p>
                                  <strong>Early leave:</strong>{" "}
                                  {match.attendance.early_leave.toFixed(1)}m
                                </p>
                                <p>
                                  <strong>Gaps:</strong>{" "}
                                  {match.attendance.gaps.toFixed(1)}m
                                </p>
                                <p>
                                  <strong>Total missed:</strong>{" "}
                                  {match.attendance.total_missed.toFixed(1)}m
                                </p>
                                {match.attendance.failure_reason && (
                                  <p className="pt-1 text-destructive">
                                    {match.attendance.failure_reason}
                                  </p>
                                )}
                              </div>
                            </TooltipContent>
                          </Tooltip>
                        ) : (
                          <span className="text-muted-foreground text-sm">
                            —
                          </span>
                        )}
                      </TableCell>

                      {/* Actions */}
                      <TableCell>{renderActionCell(match)}</TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </div>
        </CardContent>

        <CardFooter className="flex items-center justify-between gap-2">
          <Button variant="outline" onClick={onBack}>
            Back
          </Button>

          <div className="flex items-center gap-2">
            <Button
              variant="secondary"
              onClick={() => {
                void handleApplyCorrections();
              }}
              disabled={isApplying || overrideCount === 0}
            >
              {isApplying ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" />
                  Applying...
                </>
              ) : (
                "Apply Corrections"
              )}
            </Button>

            <Button
              onClick={() => {
                void handleNext();
              }}
              disabled={isApplying}
            >
              Next
            </Button>
          </div>
        </CardFooter>
      </Card>
    </TooltipProvider>
  );
}
