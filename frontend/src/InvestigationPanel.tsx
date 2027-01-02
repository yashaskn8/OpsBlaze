import { useState } from "react";
import "./casebook.css";
import type { Investigation } from "./api";
import { OverviewIcon } from "./overviewArt";
import { advisoryFallbackMessage, handoffGuidance, observationScopeNotice, recordedOutcomeScopeNotice, recordedClaimFreshnessNotice, evidenceReadbackNotice, evidenceClockText, recordedEvidenceAdmission } from "./investigationGuidance";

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
  const admission = recordedEvidenceAdmission(step.historical_evidence_admission);

  return <article className="audit-item casebook-step">
    <header className="casebook-step-head"><span className="casebook-marker" aria-hidden="true">{String(step.step_no).padStart(2, "0")}</span>
      <div><strong>Step {step.step_no}</strong><span>{humanize(step.decision)}</span></div>
      <small className="casebook-step-count">{step.evidence.length} {step.evidence.length === 1 ? "evidence record" : "evidence records"}</small></header>
    <p className="casebook-probe">Probe: <code>{step.probe_id}</code></p>
    {step.recorded_at != null && <p className="muted">Step recorded: {evidenceClockText(step.recorded_at)}</p>}
    {admission ? <section className="casebook-proof" aria-label="Original evidence admission">
      <h4>Original evidence admission (decision-time)</h4>
      <p>Evaluated at: <strong>{evidenceClockText(admission.evaluated_at)}</strong></p>
      <p><strong>{admission.admitted_fresh_records}</strong> of <strong>{admission.total_supplied_records}</strong> supplied records admitted fresh at evaluation · {admission.withheld_records} withheld</p>
      <p className="muted">Supplied envelopes counted at that evaluation, not unique or independent observations. Current cited-record freshness is shown separately.</p>
      <details><summary>Original admission breakdown</summary>
        <dl>
          {Object.entries(admission.exclusive_admission_counts).map(([state, count]) =>
            <div key={state}><dt>{humanize(state)}</dt><dd>{count}</dd></div>)}
          <div><dt>Ordinary analysis fresh records</dt><dd>{admission.ordinary_analysis_fresh_records}</dd></div>
          <div><dt>Separately routed request trace records</dt><dd>{admission.separately_routed_request_trace_records}</dd></div>
        </dl>
      </details>
      <p className="muted">This receipt does not establish required telemetry coverage, source authenticity, or causal certification.</p>
    </section> : <p className="muted">Original evidence admission is unavailable for this step; no counts are inferred from cited records.</p>}
    {hypotheses.length > 0 && <p className="muted">Recorded hypothesis roles and statuses do not independently certify an incident root cause.</p>}
    {hypotheses.length > 0 ? <ul aria-label="Competing hypotheses">
      {hypotheses.map(hypothesis => {
        const labelText = causeLabels[hypothesis.cause] ?? humanize(hypothesis.cause);
        const key = `${hypothesis.service ?? ""}:${hypothesis.cause}`;
        const statusText = statusLabels[hypothesis.status] ?? humanize(hypothesis.status);
        const scopeNotice = observationScopeNotice(hypothesis);
        const freshnessNotice = recordedClaimFreshnessNotice(hypothesis, step.evidence);
        return <li className="casebook-hypothesis" data-status={hypothesis.status} key={key}>
          <strong>{hypothesis.service ? `${hypothesis.service}: ${labelText}` : labelText}</strong>
          {hypothesis.role ? ` · ${humanize(hypothesis.role)}` : ""} · {statusText}
          {scopeNotice && <p className="muted">{scopeNotice}</p>}
          {freshnessNotice && <p className="muted">{freshnessNotice}</p>}
          {[
            { label: "Supporting evidence", ids: hypothesis.supporting_evidence_ids },
            { label: "Counterevidence", ids: hypothesis.counter_evidence_ids },
          ].map(({ label, ids }) => ids.length > 0 && <ul key={label} aria-label={label}>
            {ids.map(id => !evidenceOrder.has(id) ? <li key={id}>{label} unavailable in this step</li> : <li key={id}>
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
    {step.evidence.length > 0 && <details id={evidenceGroup} className="casebook-proof">
      <summary>Evidence for step {step.step_no}</summary>
      {step.evidence.map(item => <div id={`${evidenceGroup}-${item.id}`} tabIndex={-1} key={item.id} className="casebook-source">
        <p className="casebook-source-meta"><span>Evidence {evidenceOrder.get(item.id)} · {item.source}</span>
          {" · "}<strong>Validity: {item.validity}</strong>
          {item.freshness && <>{" · "}<strong>Freshness: {item.freshness}</strong></>}
        </p>
        {(item.observed_at !== undefined || item.captured_at !== undefined || item.expires_at !== undefined) && <dl>
          <dt>Observed</dt><dd>{evidenceClockText(item.observed_at)}</dd>
          <dt>Captured</dt><dd>{evidenceClockText(item.captured_at)}</dd>
          <dt>Expires</dt><dd>{evidenceClockText(item.expires_at)}</dd>
        </dl>}
        {item.source_location?.status === "RUNTIME_LOCATION_ONLY" && <p>
          <a href={item.source_location.href} target="_blank" rel="noreferrer">
            {item.source_location.path}:{item.source_location.line} ({item.source_location.function})
          </a> · Observed runtime location, not a confirmed code defect.
        </p>}
        <code>{item.redacted_excerpt}</code>
      </div>)}
    </details>}
    {step.incomplete_evidence && <p className="muted">Some evidence references are incomplete or unavailable. Unsupported conclusions are withheld.</p>}
  </article>;
}

type CaseProps = { report: Investigation; stale: boolean; submittedHandoff: Investigation["operator_handoff"] };

export function InvestigationPanel(props: CaseProps) {
  return <Casebook key={props.report.incident.id} {...props}/>;
}

function Casebook({ report, stale, submittedHandoff }: CaseProps) {
  const [view, setView] = useState("all");
  const steps = report.steps.filter(step => view === "all" || (view === "incomplete"
    ? !!step.incomplete_evidence : step.competing_hypotheses?.some(h => h.counter_evidence_ids.length > 0)));
  const cited = new Map<string, { step: number; anchor: string }>();
  for (const step of report.steps) for (const item of step.evidence) {
    if (!cited.has(item.id)) cited.set(item.id, { step: step.step_no, anchor: `investigation-${report.incident.id}-step-${step.step_no}-${item.id}` });
  }
  function reference(id: string | null, text: string) {
    if (!id) return <small className="casebook-absent">No {text.toLowerCase()} recorded</small>;
    const target = cited.get(id);
    if (!target) return <small className="casebook-absent">{text}: <code>{id}</code> · not in loaded steps</small>;
    return <button type="button" className="casebook-jump" onClick={() => {
      setView("all");
      requestAnimationFrame(() => {
        const destination = document.getElementById(target.anchor);
        if (!destination) return;
        const disclosure = destination.closest("details");
        if (disclosure) disclosure.open = true;
        destination.focus({ preventScroll: true });
        destination.scrollIntoView({ block: "nearest" });
      });
    }}>{text} · step {target.step}</button>;
  }
  const { probe_budget: budget, latest_assessment: assessment, recovery } = report;
  const operatorHandoff = report.operator_handoff ?? submittedHandoff;
  const handoff = report.incident.status_projection === "NEEDS_REVIEW" || operatorHandoff != null;
  const handoffReason = operatorHandoff?.reason_code
    ?? (assessment?.outcome === "ABSTAINED" ? assessment.reason : undefined);
  const fallback = report.advisory_fallback_reason;
  const outcome = recovery?.latest_outcome_label;
  const outcomeScope = recordedOutcomeScopeNotice(recovery);
  const witnessTime = recovery?.admission_to_recorded_witness_ms;
  const effect = report.latest_effect_state;
  const unresolved = effect === "UNKNOWN";
  const pending = !outcome && (report.incident.status_projection === "EXECUTING"
    || unresolved || effect === "SENT" || effect === "VERIFIED");
  const adverse = outcome === "FAILED" || outcome === "INCONCLUSIVE" || outcome === "DISPUTED";

  return <div className="audit casebook" aria-labelledby="investigation-title">
    <header className="casebook-title"><div className="atlas-title"><span className="atlas-emblem"><OverviewIcon name="files"/></span><div><span className="casebook-kicker">Incident dossier</span><h3 id="investigation-title">Investigation</h3></div></div>
      <span className="casebook-id" title={report.incident.id}>{report.incident.id}</span></header>
    {stale && <p className="muted" role="status">Last fetched details only; current evidence and conclusions are unconfirmed. Refresh before relying on recovery recommendations.</p>}
    {handoff && <div className="audit-item casebook-handoff" role="status">
      <strong className="casebook-heading-with-icon"><OverviewIcon name="person"/>{stale ? "Last recorded handoff" : "Operator handoff"}</strong>
      <p>{handoffReason ? humanize(handoffReason) : "Review required"}</p>
      {operatorHandoff ? <ol>
        {operatorHandoff.next_steps.map((step, index) => <li key={index}>{step}</li>)}
      </ol> : <p>{handoffGuidance(handoffReason)}</p>}
    </div>}
    {fallback && <p className="muted" role="status">
      <strong>Runbook fallback.</strong> {advisoryFallbackMessage(fallback)}
    </p>}
    <dl className="casebook-summary">
      <div className="casebook-budget"><dt>Probe budget</dt><dd><span className="casebook-budget-num">{budget.used}</span> used · {budget.remaining} remaining of {budget.limit}
        {Number.isFinite(budget.used) && Number.isFinite(budget.limit) && budget.limit > 0 && budget.used >= 0 && budget.used <= budget.limit && <meter className="casebook-gauge" aria-label="Probe budget used" value={budget.used} min={0} max={budget.limit}/>}</dd></div>
      <div><dt>Assessment</dt><dd>{assessment
        ? `Step ${assessment.step_no}: ${humanize(assessment.outcome)} · ${humanize(assessment.reason)}`
        : "Pending"}</dd></div>
      <div data-effect={effect??"UNRECORDED"}><dt>Effect receipt</dt><dd>{effect ?? "No effect recorded"}</dd></div>
    </dl>
    {unresolved && <p role="status" className="error">Effect is UNKNOWN. Independent confirmation is pending.</p>}
    <section id="investigation-outcome" tabIndex={-1} aria-labelledby="investigation-outcome-title" className="audit-item casebook-outcome" data-adverse={adverse || undefined}>
      <h4 id="investigation-outcome-title" className="casebook-heading-with-icon"><OverviewIcon name="files"/>Outcome record</h4>
      <p role="status" className={adverse ? "error" : "muted"}>{outcome
        ? `${humanize(outcome)} · revision ${recovery?.latest_outcome_revision}`
        : pending ? "Pending independent confirmation" : "No outcome recorded"}</p>
      {outcomeScope && <p className="muted">{outcomeScope}</p>}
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
    {report.recommendations_withheld === true && <p role="status">Recorded recovery recommendations are withheld. Review fresh, complete evidence before requesting recovery guidance.</p>}
    {report.recommendations && report.recommendations.length > 0 && <section aria-label="Read-only recovery recommendations" className="audit-item casebook-recommendations">
      <header><span className="casebook-kicker">Advisory</span><h4 className="casebook-heading-with-icon"><OverviewIcon name="layers"/>Read-only recovery recommendations</h4></header>
      <p className="muted">Advisory only. External execution is disabled and requires explicit human approval.</p>
      <ul className="casebook-recommendation-list">
        {report.recommendations.map(rec => <li key={`${rec.target_service}:${rec.fault_class}`}>
          <strong>{rec.target_service} ({causeLabels[rec.fault_class] ?? humanize(rec.fault_class)})</strong>: {rec.action_objective}
          <details className="casebook-contract"><summary>Review basis and safeguards</summary>
            <dl><dt>Authorization</dt><dd>{rec.required_authorization}</dd><dt>Rollback plan</dt><dd>{rec.rollback_plan}</dd></dl>
            {rec.postcondition_checks.length > 0 && <><strong>Postcondition checks</strong><ul>{rec.postcondition_checks.map((check,index)=><li key={index}>{check}</li>)}</ul></>}
            {rec.supporting_evidence_ids.length > 0 && <div className="casebook-refs">{rec.supporting_evidence_ids.map((id,index)=><div key={id}>{reference(id, "Evidence " + (index + 1))}</div>)}</div>}
          </details>
        </li>)}
      </ul>
    </section>}
    {report.dependency_impact && report.dependency_impact.length > 0 && <section aria-label="Potential dependency impact" className="audit-item casebook-dependencies">
      <header><span className="casebook-kicker">Recorded dependencies</span><h4 className="casebook-heading-with-icon"><OverviewIcon name="trace"/>Potential dependency impact</h4></header>
      <p className="muted">These services depend on a recommended target. Health is shown separately; a dependency does not prove an outage or its cause.</p>
      {report.dependency_impact.map(group => <div className="casebook-impact" key={group.target_service}>
        <strong>If {group.target_service} is interrupted</strong>
        <div>{reference(group.dependency_evidence_id, "Dependency observation")}</div>
        <ul>
          {group.dependents.map(dependent => <li key={dependent.service}>{dependent.service}: {dependent.health === "UNVERIFIED"
            ? "no verified current health observation"
            : `observed ${humanize(dependent.health)}`}<div>{reference(dependent.health_evidence_id, "Health observation")}</div></li>)}
        </ul>
      </div>)}
    </section>}
    <header className="casebook-log"><div><span className="casebook-kicker">Decision trail</span><h4>Recorded steps</h4></div>
      {report.steps.length > 0 && <label>Show steps<select value={view} onChange={event => setView(event.target.value)}>
        <option value="all">All recorded steps</option><option value="counter">With counterevidence</option>
        <option value="incomplete">With unavailable references</option></select></label>}</header>
    <p className="muted">{evidenceReadbackNotice(report.evidence_view, cited.size, report.steps.some(step => recordedEvidenceAdmission(step.historical_evidence_admission) !== null))}</p>
    {view !== "all" && <p role="status">{steps.length} of {report.steps.length} loaded steps match this filter.</p>}
    {report.steps.length === 0 && <p className="muted">No investigation steps recorded.</p>}
    {report.steps_truncated && <p className="muted">Showing the latest 20 steps.</p>}
    {steps.map(step => <InvestigationStep key={step.step_no} step={step} incidentId={report.incident.id} />)}
  </div>;
}
