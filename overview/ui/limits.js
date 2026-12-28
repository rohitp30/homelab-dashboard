"use strict";
const LIMITS = (() => {
  const session = "Session (5h)";
  const weekly = "Weekly";
  const roomThreshold = 95;
  const clock = new Intl.DateTimeFormat(undefined, {hour: "numeric", minute: "2-digit"});
  const calendar = new Intl.DateTimeFormat(undefined, {month: "short", day: "numeric"});
  const resetFormat = new Intl.DateTimeFormat(undefined, {
    month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
  });

  const available = window => Number.isFinite(window?.usedPercent);
  const windowFor = (account, label) => account.windows?.find(window => window.label === label);

  function nextReset(windows, now) {
    return windows.reduce((earliest, window) => {
      const time = Date.parse(window.resetsAt);
      return time > now && time < earliest ? time : earliest;
    }, Infinity);
  }

  function summarize(windows, now) {
    const known = windows.filter(available);
    return {
      used: known.length ? known.reduce((sum, window) => sum + window.usedPercent / known.length, 0) : null,
      reset: nextReset(known, now),
    };
  }

  function resetLabel(time, now) {
    if (!Number.isFinite(time)) return "Reset time unavailable";
    const minutes = Math.ceil((time - now) / 60000);
    const hours = Math.floor(minutes / 60);
    const relative = time <= now ? "reset time passed" : `in ${hours ? hours + "h " : ""}${minutes % 60}m`;
    return `<time datetime="${new Date(time).toISOString()}">${U.esc(resetFormat.format(time))}</time> <span>${relative}</span>`;
  }

  function resetFact(time) {
    if (!Number.isFinite(time)) return "—";
    return `<time datetime="${new Date(time).toISOString()}">${U.esc(clock.format(time))}<small>${U.esc(calendar.format(time))}</small></time>`;
  }

  const meterValue = used => Math.min(100, Math.max(0, Math.round(used)));

  function usageBar(used, label) {
    const fill = meterValue(used);
    const state = used >= roomThreshold ? "critical" : used >= 80 ? "low" : "normal";
    const attrs = label
      ? `role="meter" aria-label="${label}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${fill}" aria-valuetext="${Math.round(used)}% used"`
      : 'aria-hidden="true"';
    return `<div class="credit-track" data-state="${state}" ${attrs}><i style="--fill:${fill}%"></i></div>`;
  }

  function accountCell(window, now) {
    if (!available(window)) return '<td class="quota-unavailable">Unavailable</td>';
    return `<td><div class="account-window"><strong>${Math.round(window.usedPercent)}%</strong>
      ${usageBar(window.usedPercent)}<small>${resetLabel(Date.parse(window.resetsAt), now)}</small></div></td>`;
  }

  function accountTable(provider, accounts, now) {
    return `<table class="account-table">
      <caption>${provider} usage by account</caption>
      <colgroup><col class="account-label-col"><col span="2"></colgroup>
      <thead><tr><th scope="col">Account</th><th scope="col">5-hour used</th><th scope="col">Weekly used</th></tr></thead>
      <tbody>${accounts.map(account => `<tr><th scope="row">${U.esc(account.label)}</th>${account.signedIn
        ? accountCell(windowFor(account, session), now) + accountCell(windowFor(account, weekly), now)
        : '<td colspan="2" class="quota-unavailable">Signed out</td>'}</tr>`).join("")}</tbody>
    </table>`;
  }

  function quotaSummary(provider, accounts, now) {
    const signed = accounts.filter(account => account.signedIn);
    const current = summarize(signed.map(account => windowFor(account, session)), now);
    const week = summarize(signed.map(account => windowFor(account, weekly)), now);
    const complete = signed.filter(account => [session, weekly].every(label => available(windowFor(account, label))));
    const room = complete.filter(account => [session, weekly].every(label => windowFor(account, label).usedPercent < roomThreshold)).length;
    const incomplete = signed.length - complete.length;
    const soonest = nextReset(signed.flatMap(account => account.windows || []), now);
    const codex = provider === "Codex";
    const combined = codex || signed.length > 1;

    return `<div class="quota-hero">
      <div class="credit-value">${current.used === null ? "—" : 100 - meterValue(current.used) + "%"}</div>
      <div class="credit-caption">left in the 5-hour window</div>
      ${current.used === null ? '<p class="quota-used">5-hour usage unavailable</p>' : `
        ${usageBar(current.used, provider + " 5-hour window used")}
        <p class="quota-used"><span>${Math.round(current.used)}% used</span>${combined ? '<small>Approx., equal weight per account</small>' : ""}</p>`}
    </div>
    <dl class="spend-facts quota-facts">
      <div><dt>Weekly used</dt><dd>${week.used === null ? "—" : Math.round(week.used) + "%"}</dd></div>
      <div><dt>5-hour reset</dt><dd>${resetFact(current.reset)}</dd></div>
      <div><dt>Weekly reset</dt><dd>${resetFact(week.reset)}</dd></div>
    </dl>
    ${!signed.length ? '<p class="quota-note">No accounts are signed in.</p>' : ""}
    ${incomplete ? `<p class="quota-note">Incomplete usage for ${incomplete} of ${signed.length} signed-in accounts.</p>` : ""}
    <details class="ops-disclosure" data-disclosure="quota-${provider}">
      <summary>Window details${combined && signed.length ? `<span class="quota-room">${room} of ${signed.length} accounts have room</span>` : ""}</summary>
      <dl class="quota-resets">
        <div><dt>Soonest reset</dt><dd>${resetLabel(soonest, now)}</dd></div>
        ${combined ? `<div><dt>Next 5-hour reset</dt><dd>${resetLabel(current.reset, now)}</dd></div>
        <div><dt>Next weekly reset</dt><dd>${resetLabel(week.reset, now)}</dd></div>` : ""}
      </dl>
      ${codex ? "" : accountTable(provider, accounts, now)}
      ${combined ? `<p class="quota-note">Each window averages signed-in accounts with reported usage. Accounts have room when both windows are below ${roomThreshold}% used.</p>` : ""}
    </details>`;
  }

  function providerPanel(provider, accounts, data, reason, mode, now) {
    const codex = provider === "Codex";
    const label = accounts.length === 1 ? accounts[0].label : "";
    const detail = codex && accounts.length && !reason
      ? viewControl("codexLimits", [["combined", "Combined"], ["accounts", "Per account"]], mode, "Codex usage view")
      : !codex && label ? `<span class="quota-label">${U.esc(label)}</span>` : "";
    let body;
    if (reason) body = `<p class="empty">Usage limits unavailable. ${U.esc(reason)}</p>`;
    else if (!data) body = K.skel(2);
    else if (!accounts.length) body = `<p class="empty">No ${provider} accounts configured.</p>`;
    else body = quotaSummary(provider, accounts, now);
    return `<section class="quota-panel" aria-label="${provider} usage limits">
      <header class="spend-toolbar"><h3>${provider}</h3>${detail}</header>${body}
    </section>`;
  }

  function view(data, error, mode) {
    const now = Date.now();
    const accounts = data?.accounts || [];
    const reason = error || data?.error;
    const codex = accounts.filter(account => account.provider === "codex");
    const claude = accounts.filter(account => account.provider === "claude");
    return `<div class="card quota-card">
      ${providerPanel("Codex", codex, data, reason, mode, now)}
      ${mode === "accounts" && codex.length && !reason ? `<div class="quota-accounts">${accountTable("Codex", codex, now)}</div>` : ""}
      ${providerPanel("Claude", claude, data, reason, mode, now)}
    </div>`;
  }

  return {view};
})();
