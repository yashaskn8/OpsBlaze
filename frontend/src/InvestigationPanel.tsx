import type { Investigation } from "./api";
import { advisoryFallbackMessage, handoffGuidance } from "./investigationGuidance";

function humanize(value: string): string {
  return value.toLowerCase().replaceAll("_", " ");
}

const causeLabels: Record<string, string> = {
  simulated_target_unhealthy: "Simulator target may be unhealthy",
  no_simulated_fault: "No simulator fault observed",
  source_unavailable: "Observation source unavailable",
  transient_or_version_drift: "Transient fault or version drift",
  application_failure: "Application failure",
  dependency_unavailable: "Dependency unavailable",
  configuration_mismatch: "Configuration mismatch",
  resource_pressure: "Resource pressure",
  database_contention: "Database contention",
  healthy_no_fault: "No operational fault observed",
  unknown_degradation: "Unconfirmed degradation",
};

const statusLabels: Record<string, string> = {
  SUPPORTED: "supported",
  CANDIDATE: "candidate",
  REFUTED: "refuted (contradicted by observation)",
  INSUFFICIENT_EVIDENCE: "insufficient evidence (unconfirmed, not disproven)",
};

function InvestigationStep({ step, incidentId }: { step: Investigation["steps"][number]; incidentId: string }) {
  const evidenceGroup = `investigation-${incidentId}-step-${step.step_no}`;
  const evidenceOrder = new Map(step.evidence.map((item, index) => [item.id, index + 1]));
  const hypotheses = step.competing_hypotheses ?? [];

  return <div className="audit-item">
    <strong>Step {step.step_no}</strong><span>{humanize(step.decision)}</span>
    <p>Probe: {step.probe_id}</p>
    {hypotheses.length > 0 ? <ul aria-label="Competing hypotheses">
      {hypotheses.map(hypothesis => {
        const labelText = causeLabels[hypothesis.cause] ?? humanize(hypothesis.cause);
        const key = `${hypothesis.service ?? ""}:${hypothesis.cause}`;
        const statusText = statusLabels[hypothesis.status] ?? humanize(hypothesis.status);
        return <li key={key}>
          <strong>{hypothesis.service ? `${hypothesis.service}: ${labelText}` : labelText}</strong>
          {hypothesis.role ? ` · ${humanize(hypothesis.role)}` : ""} · {statusText}
          {[
            { label: "Supporting evidence", ids: hypothesis.supporting_evidence_ids },
            { label: "Counterevidence", ids: hypothesis.counter_evidence_ids },
          ].map(({ label, ids }) => ids.length > 0 && <ul key={label} aria-label={label}>
            {ids.map(id => <li key={id}>
              <a href={`#${evidenceGroup}-${id}`} onClick={event => {
                const destination = document.getElementById(`${evidenceGroup}-${id}`);
                if (!destination) return;
                event.preventDefault();
                const group = document.getElementById(evidenceGroup);
                if (group instanceof HTMLDetailsElement) group.open = true;
                destination.focus({ preventScroll: true });
                destination.scrollIntoView({ block: "nearest" });
              }}>{label} {evidenceOrder.get(id)} for {labelText}</a>
            </li>)}
          </ul>)}
        </li>;
      })}
    </ul> : step.hypotheses.length > 0 && <ul aria-label="Recorded hypothesis labels">
      {step.hypotheses.map(cause => <li key={cause}>{causeLabels[cause] ?? humanize(cause)}</li>)}
    </ul>}
    {step.evidence.length > 0 && <details id={evidenceGroup}>
      <summary>Evidence for step {step.step_no}</summary>
      {step.evidence.map(item => <div id={`${evidenceGroup}-${item.id}`} tabIndex={-1} key={item.id}>
        <p>Evidence {evidenceOrder.get(item.id)} · {item.source} · {item.freshness === "EXPIRED" ? item.freshness : item.validity}</p>
        {item.source_location?.status === "RUNTIME_LOCATION_ONLY" && <p>
          <a href={item.source_location.href} target="_blank" rel="noreferrer">
            {item.source_location.path}:{item.source_location.line} ({item.source_location.function})
          </a> · Observed runtime location, not a confirmed code defect.
        </p>}
        <code>{item.redacted_excerpt}</code>
      </div>)}
    </details>}
    {step.incomplete_evidence && <p className="muted">Some evidence references are unavailable.</p>}
  </div>;
}

export function InvestigationPanel({ report, stale, submittedHandoff }: {
  report: Investigation; stale: boolean; submittedHandoff: Investigation["operator_handoff"];
}) {
  const { probe_budget: budget, latest_assessment: assessment, recovery } = report;
  const operatorHandoff = report.operator_handoff ?? submittedHandoff;
  const handoff = report.incident.status_projection === "NEEDS_REVIEW" || operatorHandoff != null;
  const handoffReason = operatorHandoff?.reason_code
    ?? (assessment?.outcome === "ABSTAINED" ? assessment.reason : undefined);
  const fallback = report.advisory_fallback_reason;
  const outcome = recovery?.latest_outcome_label;
  const witnessTime = recovery?.admission_to_recorded_witness_ms;
  const effect = report.latest_effect_state;
  const unresolved = effect === "UNKNOWN";
  const pending = !outcome && (report.incident.status_projection === "EXECUTING"
    || unresolved || effect === "SENT" || effect === "VERIFIED");
  const adverse = outcome === "FAILED" || outcome === "INCONCLUSIVE" || outcome === "DISPUTED";

  return <div className="audit" aria-labelledby="investigation-title">
    <h3 id="investigation-title">Investigation</h3>
    {stale && <p className="muted">Last fetched details</p>}
    {handoff && <div className="audit-item" role="status">
      <strong>{stale ? "Last recorded handoff" : "Operator handoff"}</strong>
      <p>{handoffReason ? humanize(handoffReason) : "Review required"}</p>
      {operatorHandoff ? <ol>
        {operatorHandoff.next_steps.map((step, index) => <li key={index}>{step}</li>)}
      </ol> : <p>{handoffGuidance(handoffReason)}</p>}
    </div>}
    {fallback && <p className="muted" role="status">
      <strong>Runbook fallback.</strong> {advisoryFallbackMessage(fallback)}
    </p>}
    <dl>
      <dt>Probe budget</dt><dd>{budget.used} used · {budget.remaining} remaining of {budget.limit}</dd>
      <dt>Assessment</dt><dd>{assessment
        ? `Step ${assessment.step_no}: ${humanize(assessment.outcome)} · ${humanize(assessment.reason)}`
        : "Pending"}</dd>
      <dt>Effect receipt</dt><dd>{effect ?? "No effect recorded"}</dd>
    </dl>
    {unresolved && <p role="status" className="error">Effect is UNKNOWN. Independent confirmation is pending.</p>}
    <section id="investigation-outcome" tabIndex={-1} aria-labelledby="investigation-outcome-title" className="audit-item">
      <h4 id="investigation-outcome-title">Outcome record</h4>
      <p role="status" className={adverse ? "error" : "muted"}>{outcome
        ? `${humanize(outcome)} · revision ${recovery?.latest_outcome_revision}`
        : pending ? "Pending independent confirmation" : "No outcome recorded"}</p>
      {outcome === "DISPUTED" && <p>Review the recorded source and obtain an independent observation before closing the incident.</p>}
      {recovery?.latest_outcome_id && <dl>
        <dt>Record ID</dt><dd className="mono">{recovery.latest_outcome_id}</dd>
        {recovery.latest_outcome_witness_source && <>
          <dt>Source</dt><dd>{humanize(recovery.latest_outcome_witness_source)}</dd>
        </>}
        {recovery.latest_outcome_recorded_at && <>
          <dt>Recorded</dt><dd>{new Date(recovery.latest_outcome_recorded_at).toLocaleString()}</dd>
        </>}
        {recovery.latest_outcome_observed_version != null && <>
          <dt>Observed target version</dt><dd>{recovery.latest_outcome_observed_version}</dd>
        </>}
        {witnessTime != null && <><dt>Simulator witness</dt><dd>{(witnessTime / 1000).toFixed(2)} s after admission</dd></>}
      </dl>}
    </section>
    {report.recommendations && report.recommendations.length > 0 && <section aria-label="Read-only recovery recommendations" className="audit-item">
      <h4>Read-only recovery recommendations</h4>
      <p className="muted">Advisory only. External execution is disabled and requires explicit human approval.</p>
      <ul>
        {report.recommendations.map(rec => <li key={`${rec.target_service}:${rec.fault_class}`}>
          <strong>{rec.target_service} ({causeLabels[rec.fault_class] ?? humanize(rec.fault_class)})</strong>: {rec.action_objective}
        </li>)}
      </ul>
    </section>}
    {report.dependency_impact && report.dependency_impact.length > 0 && <section aria-label="Potential dependency impact" className="audit-item">
      <h4>Potential dependency impact</h4>
      <p className="muted">These services depend on a recommended target. Health is shown separately; a dependency does not prove an outage or its cause.</p>
      {report.dependency_impact.map(group => <div key={group.target_service}>
        <strong>If {group.target_service} is interrupted</strong>
        <ul>
          {group.dependents.map(dependent => <li key={dependent.service}>{dependent.service}: {dependent.health === "UNVERIFIED"
            ? "no verified current health observation"
            : `observed ${humanize(dependent.health)}`}</li>)}
        </ul>
      </div>)}
    </section>}
    {report.steps.length === 0 && <p className="muted">No investigation steps recorded.</p>}
    {report.steps_truncated && <p className="muted">Showing the latest 20 steps.</p>}
    {report.steps.map(step => <InvestigationStep key={step.step_no} step={step} incidentId={report.incident.id} />)}
  </div>;
}
