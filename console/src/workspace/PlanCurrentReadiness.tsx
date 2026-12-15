import { useCallback, useState } from "react";
import { ProgramReadiness } from "../components/ProgramReadiness";
import { api } from "./auth";
import { programReference } from "./programReference";

export function PlanCurrentReadiness({
  application,
  reference,
}: {
  application: string;
  reference: { program_sha256?: unknown; run?: unknown };
}) {
  const [open, setOpen] = useState(false);
  const load = useCallback(
    (signal: AbortSignal) =>
      api<unknown>(
        `/applications/${encodeURIComponent(application)}/migration-readiness`,
        undefined,
        undefined,
        signal,
      ),
    [application],
  );
  let program;
  try {
    program = programReference(
      JSON.stringify({
        program_sha256: reference.program_sha256,
        run: reference.run,
      }),
    );
  } catch {
    return <p className="workspace-muted">계획의 검증 프로그램 참조 미확인</p>;
  }
  if (!program) return null;
  return (
    <details onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>현재 계획의 검증 근거</summary>
      {open && (
        <ProgramReadiness
          loadReadiness={load}
          native
          binding={{
            programSha256: program.program_sha256,
            runId: program.run.run_id,
          }}
        />
      )}
    </details>
  );
}
