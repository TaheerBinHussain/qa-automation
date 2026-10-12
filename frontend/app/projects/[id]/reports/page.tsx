"use client";
import Link from "next/link";
import { download } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useProject } from "@/components/ProjectContext";
import { Button, Card, Spinner, StatusBadge, Table, useAction } from "@/components/ui";

export default function Reports() {
  const { project } = useProject();
  const { data } = useApi<any[]>(`/projects/${project.id}/reports`);
  const { run } = useAction();
  return (
    <Card title="Report history">
      {!data ? <Spinner /> : (
        <Table head={["Run", "Version", "Status", "Overall", "Passed", "Failed", "Blocked", "Skipped", "Generated", ""]} empty="Reports are generated automatically at the end of each run.">
          {data.map((r) => (
            <tr key={r.id} className="border-b border-line last:border-0">
              <td className="px-2 py-1.5"><Link className="mono text-brand" href={`/projects/${project.id}/runs/${r.run_id}`}>{r.run_key}</Link></td>
              <td className="px-2 py-1.5">v{r.version}</td><td className="px-2 py-1.5"><StatusBadge status={r.status} /></td>
              <td className="px-2 py-1.5">{r.summary?.overall_status}</td>
              <td className="px-2 py-1.5 tabular-nums">{r.summary?.passed}</td><td className="px-2 py-1.5 tabular-nums">{r.summary?.failed}</td>
              <td className="px-2 py-1.5 tabular-nums">{r.summary?.blocked}</td><td className="px-2 py-1.5 tabular-nums">{r.summary?.skipped}</td>
              <td className="px-2 py-1.5 text-xs">{fmtDate(r.generated_at)}</td>
              <td className="whitespace-nowrap px-2 py-1.5 text-right">
                {r.has_client_pdf && <Button size="sm" variant="ghost" onClick={() => run("c" + r.id, () => download(`/reports/${r.id}/download?format=pdf&audience=client`, `qa-report-${r.run_key}-v${r.version}-client.pdf`))}>Download client report</Button>}
                {r.has_pdf && <Button size="sm" variant="ghost" onClick={() => run("p" + r.id, () => download(`/reports/${r.id}/download?format=pdf`, `qa-report-${r.run_key}-v${r.version}.pdf`))}>Full PDF</Button>}
                {r.has_json && <Button hint="Download this version of the report as data" size="sm" variant="ghost" onClick={() => run("j" + r.id, () => download(`/reports/${r.id}/download?format=json`, `qa-report-${r.run_key}-v${r.version}.json`))}>JSON</Button>}
              </td>
            </tr>
          ))}
        </Table>
      )}
    </Card>
  );
}
