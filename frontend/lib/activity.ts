/** Activity log rows in plain words. The raw action name, IDs, IP and details stay available behind
 *  "Technical details"; this file only decides the sentence a person reads. */
type Row = { action: string; actor?: string | null; actor_user_id?: string | null; actor_api_key_id?: string | null;
  project_id?: string | null; entity_type?: string | null; details?: Record<string, any> | null };

const host = (u: unknown) => { try { return new URL(String(u)).host.replace(/^www\./, ""); } catch { return String(u || "").replace(/^https?:\/\//, "").replace(/\/$/, ""); } };
const n = (count: unknown, one: string, many = one + "s") => { const c = Number(count) || 0; return `${c} ${c === 1 ? one : many}`; };

export function who(a: Row, myUserId?: string | null): string {
  if (a.actor_user_id && a.actor_user_id === myUserId) return "You";
  if (a.actor_api_key_id || /^api-key:/i.test(a.actor || "")) return "A script (API key)";
  const actor = (a.actor || "").trim();
  if (!actor || /^(system|worker|scheduler|platform)$/i.test(actor)) return "The platform";
  return actor.includes("@") ? actor.split("@")[0] : actor;
}

export function describeActivity(a: Row, myUserId?: string | null, projectName?: string): string {
  const d = a.details || {}, w = who(a, myUserId), me = w === "You";
  const s = (k: string) => (d[k] == null ? "" : String(d[k]));
  const proj = projectName ? ` “${projectName}”` : "";
  // The site by its address when the record has one, otherwise the project's name.
  const site = d.url || d.target || d.start_url ? ` ${host(d.url || d.target || d.start_url)}` : proj;
  const their = me ? "your" : "their";
  switch (a.action) {
    case "auth.login": return `${w} signed in`;
    case "auth.logout": return w === "The platform" ? "Someone signed out" : `${w} signed out`;
    case "auth.login_failed": return `A sign-in failed${s("email") || (a.actor || "").includes("@") ? ` for ${s("email") || a.actor}` : ""} (wrong email or password)`;
    case "auth.signup": return `${w} created the organization`;
    case "auth.password_changed": return `${w} changed ${their} password`;
    case "auth.password_change_failed": return `${w} tried to change ${their} password, but the current password was wrong`;
    case "org.updated": return `${w} changed the organization's settings`;
    case "org.member_added": return `${w} added ${s("email") || "a member"}${s("role") ? ` as ${s("role")}` : ""}`;
    case "org.member_removed": return `${w} removed ${s("email") || "a member"} from the organization`;
    case "org.member_role_changed": return `${w} changed ${s("email") || "a member"}'s role${s("role") ? ` to ${s("role")}` : ""}`;
    case "project.created": return `${w} created the project${s("name") ? ` “${s("name")}”` : proj}`;
    case "project.deleted": return `${w} deleted the project${proj}`;
    case "project.updated":
      if (d.archived === true) return `${w} archived the project${proj}`;
      if (d.archived === false) return `${w} restored the project${proj}`;
      return `${w} changed the settings of the project${proj}`;
    case "project.member_set": return `${w} gave ${s("email") || "a member"} the role ${s("role") || "…"} in the project${proj}`;
    case "project.member_removed": return `${w} removed a member's special role in the project${proj}`;
    case "target.created": return `${w} added the site${site} to test`;
    case "target.updated": return `${w} changed what may be tested on${site || " the site"}`;
    case "target.deleted": return `${w} removed a site from the project${proj}`;
    case "target.authorized": return `${w} confirmed the authorization to test${site || " the site"}`;
    case "target.authorization_revoked": return `${w} withdrew the authorization to test${site || " the site"}`;
    case "target.ownership_verified": return `${w} proved ownership of${site || " the site"}`;
    case "environment.created": return `${w} added an environment${proj && ` to${proj}`}`;
    case "environment.updated": return `${w} changed an environment${proj && ` of${proj}`}`;
    case "environment.deleted": return `${w} deleted an environment${proj && ` of${proj}`}`;
    case "credential.created": return `${w} saved a login for testing${s("name") ? ` (“${s("name")}”)` : ""}${proj && ` in${proj}`}`;
    case "credential.rotated": return `${w} replaced a saved login${proj && ` in${proj}`}`;
    case "credential.tested": return `${w} checked that a saved login still works`;
    case "credential.deleted": return `${w} deleted a saved login${proj && ` from${proj}`}`;
    case "login_recording.started": return `${w} started recording a login${site ? ` on${site}` : ""}`;
    case "login_recording.saved": return `${w} saved a recorded login${proj && ` in${proj}`}`;
    case "website.uploaded": return `${w} uploaded website code to test`;
    case "requirement.uploaded": case "requirement.added": return `${w} added a requirements document${proj && ` to${proj}`}`;
    case "requirement.toggled": return `${w} switched a requirements document on or off`;
    case "requirement.deleted": return `${w} deleted a requirements document`;
    case "discovery.started": return `${w} started mapping${site || " the site"}`;
    case "discovery.cancel_requested": return `${w} stopped the mapping of${site || " the site"}`;
    case "discovery.completed":
      if (/cancel/i.test(s("status"))) return `Mapping${site ? ` of${site}` : ""} was stopped (${n(d.pages, "page")} mapped so far)`;
      if (/fail/i.test(s("status"))) return `Mapping${site ? ` of${site}` : ""} failed`;
      return `Mapping${site ? ` of${site}` : ""} finished: ${n(d.pages, "page")} mapped`;
    case "tests.generation_requested": return `${w} asked for test cases to be written${proj && ` for${proj}`}`;
    case "tests.generation_completed": return `Test cases were written${proj && ` for${proj}`}`;
    case "tests.validated": return `The new test cases were checked${d.created != null ? `: ${n(Array.isArray(d.created) ? d.created.length : d.created, "test case")} kept` : ""}`;
    case "tests.auto_approved": return `${n(d.count ?? d.approved ?? (Array.isArray(d.test_ids) ? d.test_ids.length : 0), "test case")} approved automatically${proj && ` in${proj}`}`;
    case "tests.bulk_approved": return `${w} approved ${n(d.count ?? (Array.isArray(d.approved) ? d.approved.length : d.approved), "test case")}`;
    case "tests.deduplicated": return `${w} removed duplicate test cases`;
    case "tests.conversion_requested": return `${w} asked for imported test cases to be turned into steps`;
    case "tests.converted": return `Imported test cases were turned into steps`;
    case "test.created": return `${w} wrote a test case by hand`;
    case "test.edited": return `${w} edited a test case`;
    case "test.approved": return `${w} approved a test case`;
    case "test.rejected": return `${w} rejected a test case`;
    case "test.enabled": return `${w} switched a test case ${d.enabled === false ? "off" : "on"}`;
    case "test.deleted": return `${w} deleted a test case`;
    case "test.regression_created": return `${w} turned a failure into a regression test`;
    case "run.started": return `${w} started a test run${s("run_key") ? ` (${s("run_key")})` : ""}${proj && ` of${proj}`}`;
    case "run.execution_started": return `A test run began${d.pending != null ? `: ${n(d.pending, "test case")} to run` : ""}`;
    case "run.cancel_requested": return `${w} stopped a test run`;
    case "run.resumed": return `${w} resumed a stopped test run`;
    case "run.results_normalized": return `The results of a test run were collected`;
    case "run.analyzed": return `The failures of a test run were explained${d.analyzed != null ? ` (${n(d.analyzed, "failure")})` : ""}`;
    case "analysis.requested": return `${w} asked for failures to be explained again`;
    case "result.reviewed": return `${w} decided a result that needed review: ${s("decision") === "defect" ? "the site is wrong" : s("decision") === "test_issue" ? "the test is wrong" : s("decision") || "decided"}`;
    case "result.review_undone": return `${w} took back a decision on a result`;
    case "report.requested": return `${w} asked for a new report`;
    case "report.generated": return `A report was built${s("run") || s("run_key") ? ` for ${s("run") || s("run_key")}` : ""}`;
    case "report.exported": return `${w} downloaded a report${s("audience") === "client" ? " (client version)" : ""}`;
    case "webhook.created": return `${w} added a webhook`;
    case "webhook.toggled": return `${w} paused or resumed a webhook`;
    case "webhook.deleted": return `${w} deleted a webhook`;
    case "api_key.created": return `${w} created an API key${s("name") ? ` “${s("name")}”` : ""}`;
    case "api_key.revoked": return `${w} revoked an API key`;
    case "job.failed": return `A background task failed${s("type") ? ` (${s("type").replace(/_/g, " ").toLowerCase()})` : ""}${s("error") ? `: ${s("error").slice(0, 140)}` : ""}`;
    case "job.retried": return `${w} started a failed task again`;
    case "job.cancel_requested": return `${w} stopped a background task`;
    case "retention.cleanup": return `Old data was removed automatically (data retention)`;
    default: {
      const [area, verb = ""] = a.action.split(".");
      return `${w}: ${area.replace(/_/g, " ")} ${verb.replace(/_/g, " ")}`.trim();
    }
  }
}

export const ACTIVITY_FILTERS: [string, string][] = [["", "Everything"], ["auth.", "Sign-ins and passwords"], ["org.", "Members and organization"],
  ["project.", "Projects"], ["target.", "Sites and authorization"], ["discovery.", "Mapping"], ["run.", "Test runs"], ["report.", "Reports"], ["api_key.", "API keys"]];
