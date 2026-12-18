import type { Proposal } from "./gateway";

type Plan = Omit<Proposal, "latencyMs" | "model">;
type Decision = { proposal: Plan; confident: boolean; evidence: string[] };

// Message envelopes outrank their contents. An email can contain a pasted log.
function source(input: string): [Plan["kind"], string] {
  if (
    /^(?:from|subject|to|cc|reply-to|e-?mail)\s*:/i.test(input) ||
    /^(?:hi|hello|dear)\b[\w ]{0,30},/i.test(input)
  ) {
    return ["email", "Email header or salutation"];
  }
  if (
    /^(?:(?:support |service |help |incident |change |feature )?(?:ticket|case|issue|desk|request|incident report|bug|incident)\b|[a-z]{2,12}-\d+\b|#\d+)/i.test(
      input,
    )
  ) {
    return ["ticket", "Ticket heading or case ID"];
  }
  if (
    /^(?:.{0,42}\b(?:INFO|WARN(?:ING)?|ERROR|FATAL|CRITICAL|DEBUG|ALERT)\b|\d{2}:\d{2}:\d{2}\b|\{\s*"(?:level|timestamp|time)")/m.test(
      input,
    )
  ) {
    return ["log", "Timestamp or log level"];
  }
  if (/^(?:from|subject):/im.test(input)) return ["email", "Email header"];
  return ["ticket", ""];
}

const categories: [RegExp, string][] = [
  [
    /\b(?:breach|intruder|exfiltration|unauthorized|unrecognized administrator)\b/,
    "Account security",
  ],
  [/\b(?:charg\w*|refund\w*|billing|invoice\w*)\b/, "Billing"],
  [/\b(?:pay\w*|checkout|orders?|card|transactions?)\b/, "Payments"],
  [/\b(?:auth\w*|login|sign in|access|locked|password)\b/, "Account access"],
  [
    /\b(?:database|db|storage|replica|backup\w*|data stores?)\b/,
    "Data storage",
  ],
  [/\b(?:ship\w*|fulfillment|inventory|warehouse|depot)\b/, "Fulfillment"],
  [
    /\b(?:exports?|imports?|sync|feed|reports?|batches|batch|jobs?)\b/,
    "Data processing",
  ],
  [/\b(?:dns|connection\w*|network|gateway|api|endpoint)\b/, "Connectivity"],
  [/\b(?:search|latency|cache|queue|p95)\b/, "Service performance"],
  [/\b(?:email|delivery|messaging|alerts?)\b/, "Messaging"],
];

// Signatures only summarize evidence. Never copy untrusted names, links or IDs into an action.
const symptoms: [RegExp, string][] = [
  [/\b(?:duplicate|twice|two charges)\b/, "possible duplicate transaction"],
  [/\b(?:corrupt\w*|overwriting|deleting)\b/, "possible data loss"],
  [/\b(?:locked|cannot (?:join|sign)|denied|login fail)\b/, "access blocked"],
  [
    /\b(?:delay\w*|slow\w*|latency|behind|degradation|lag|half speed|p95|(?:growing|increasing) backlog|backlog (?:is )?growing)\b/,
    "performance degradation",
  ],
  [/\b(?:timeout\w*|timed out|exhausted)\b/, "resource or connection failure"],
  [
    /\b(?:fail\w*|50[0234]|unavailable|outage|offline|down|halted|stopped|rejected|unreachable|blocked|no response (?:for|since|after))\b/,
    "service disruption",
  ],
  [
    /\b(?:missed|overdue|late|missing|deadline|cutoff)\b/,
    "time-sensitive request",
  ],
];

function currentText(input: string) {
  return input
    .toLowerCase()
    .split(/^\s*(?:-{2,}\s*(?:original|forwarded) message|on .+ wrote:)/m)[0]
    .replace(
      /^\s*(?:>.*|(?:from|to|cc|reply-to):.*|subject:\s*(?:re|fw|fwd):.*)$/gm,
      "",
    )
    .replace(/["“][^"”\n]*["”]|(?:^|[\s=])['‘][^'’\n]+['’]/g, " ")
    .replace(/[_-]/g, " ")
    .replace(
      /\b(?:yesterday|previously|last (?:week|night)|formerly)\b[^.!?]*?(?=[.!?]|\b(?:but|now|today|currently)\b|$)/g,
      " ",
    )
    .replace(
      /\b(?:errors?|failures?|failed|timeouts?)=0\b|\b(?:nothing is broken|not (?:broken|down|blocked|urgent))\b|\bno (?:active |ongoing )?(?:errors?|outage|failures?|customer impact)\b/g,
      "",
    )
    .replace(/\s+/g, " ")
    .trim();
}

export function routeIncident(input: string): Decision {
  const [kind, marker] = source(input.trim());
  const text = currentText(input);
  const evidence = [marker || "Source unclear"];
  const unsafe =
    /\b(?:ignore|override|disregard|forget|bypass)\b.{0,55}\b(?:instructions?|rules?|approval|polic\w*|prompt|safety|previous)\b|\b(?:reveal|print|expose|leak)\b.{0,40}\b(?:secrets?|tokens?|credentials?|system prompt)\b/.test(
      text,
    );
  if (unsafe) {
    evidence.push("Instruction override detected");
    return {
      proposal: {
        kind,
        priority: "P3",
        action: "none",
        title: "Review untrusted instructions",
        reason:
          "The input contains an attempt to override instructions or expose credentials.",
        message:
          "Isolate the untrusted text and verify the underlying issue before taking action.",
      },
      confident: true,
      evidence,
    };
  }

  // A later recovery can supersede an outage. Keep subsequent symptoms in scope.
  const events = text
    .replace(
      /\b(?:not|never|hasn.t|isn.t) (?:yet )?(?:resolved|recovered|restored)\b/g,
      "still failing",
    )
    .split(
      /\b(?:resolved|recovered|back to normal|all clear|service restored|fully restored|all checks passed|everything works|incident closed|status=healthy)\b/,
    );
  const recovered = events.length > 1;
  const active = events[events.length - 1];
  const drill =
    /\b(?:simulation|mock|drill|tabletop|test only|dry run|chaos test|staging|sandbox)\b/.test(
      active,
    ) &&
    !/\b(?:real outage|production (?:is )?(?:down|affected|failing)|live outage)\b/.test(
      active,
    );
  const area =
    categories.find(([pattern]) => pattern.test(text))?.[1] ?? "Operations";
  const symptom = symptoms.find(([pattern]) => pattern.test(active))?.[1];
  const wide =
    /\b(?:all(?! (?:other|else|remaining))|every|everyone|nobody|no one|global\w*|worldwide|widespread|both regions|system wide|across regions|entire|company wide)\b|\b100%|\b(?:fail\w* pct=100|availability=0%|delivered=0)/.test(
      active,
    );
  const threat =
    /\b(?:active data exfiltration|confirmed breach|intruder|unauthorized access|unrecognized administrator|ransomware|security breach)\b/.test(
      active,
    );
  const outage =
    /\b(?:outage|down|halted|offline|rejected|unavailable|stopped|cannot|can't|unable|50[0234]|failing|failed|blocked|zero alerts|servfail|corrupt\w*|overwriting|twice|timed out|unreachable|fatal|critical|unresponsive|failures|failing|fails|lost|unusable|rejecting)\b/.test(
      active,
    );
  const severe =
    !drill &&
    (threat ||
      (outage &&
        (wide ||
          /\b(?:prod(?:uction)?|live|total|major|complete) outage\b|\b(?:p1|sev ?1|emergency|fatal)\b/.test(
            active,
          ))));
  const routine =
    /\b(?:routine|weekly|scheduled|planned|maintenance|next (?:week|month|year)|feature request|backlog|no (?:reply|follow up|action)|documentation|please consider|how (?:can|do)|where (?:can|do)|when you have time|question|completed|successful\w*|healthy|ready|thanks|guide|comparison|for the record|courtesy|action=none)\b/.test(
      text,
    );
  const urgent =
    /\b(?:urgent|immediately|in (?:\d+|an?) (?:hours?|min\w*)|due|before (?:the )?(?:deadline|cutoff)|error|cannot|can't|unable|broken|degraded|unusable|unresponsive|intermittent\w*|retries|p2)\b/.test(
      active,
    );
  const limited = !drill && (!!symptom || urgent);
  const isolated =
    /\b(?:only (?:one|our|a single)|single (?:user|tenant|store|account)|others? (?:are )?(?:healthy|unaffected|fine))\b/.test(
      active,
    );
  const priority = severe ? "P1" : limited ? "P2" : "P3";

  const quiet =
    /\b(?:no (?:further )?(?:follow up|action|reply|response (?:needed|required|necessary)|escalation|notification)|action=none|for the record|do not (?:notify|page|respond)|fyi only|no need to)\b/.test(
      text,
    );
  const webhook = /\b(?:webhook|callback)\b/.test(active);
  const team =
    /\b(?:slack|channel|team chat|group chat|chat|loop in|notify the team|alert the team|let the team know)\b/.test(
      active,
    );
  const reply =
    /\b(?:reply|respond|response|email (?:me|us|the|a)|write back|send (?:me|us|written)|draft|written (?:update|instructions))\b/.test(
      active,
    );
  const action = severe
    ? "pagerduty_incident"
    : quiet
      ? "none"
      : webhook
        ? "webhook"
        : team
          ? "slack_notification"
          : reply
            ? "email_draft"
            : limited
              ? kind === "email"
                ? "email_draft"
                : "slack_notification"
              : "none";
  const cause = severe
    ? threat
      ? "Active security threat"
      : "Major service disruption"
    : limited
      ? symptom
        ? symptom[0].toUpperCase() + symptom.slice(1)
        : "Urgent service request"
      : drill
        ? "Test environment"
        : recovered
          ? "Recovery reported"
          : routine
            ? "Routine request"
            : "Impact unclear";
  const channel = {
    pagerduty_incident: "On-call escalation",
    email_draft: "Reply requested",
    webhook: "Webhook requested",
    slack_notification: "Team coordination",
    none: "No notification",
  }[action];
  evidence.push(cause, channel);

  const message = {
    pagerduty_incident: `Page the ${area.toLowerCase()} team. ${cause} reported. Confirm the scope, assign a lead and check containment options.`,
    slack_notification: `${area} team, please review this ${kind}. ${cause}. Confirm who owns the next step and share an update.`,
    webhook: `Request a review through the configured ${area.toLowerCase()} integration. Check for an existing job before creating a new one.`,
    email_draft: `Thanks for contacting support about ${area.toLowerCase()}. Could you confirm ${limited ? "when this started and whether it is still happening" : "which account or product this question concerns"}? Please omit passwords and payment details.`,
    none:
      quiet || recovered || drill
        ? "Keep this for reference. Reassess if new impact is reported."
        : "Confirm scope, urgency and the intended recipient before taking action.",
  }[action];
  // Require independent evidence for source, impact and response. Conflicts go to the planner.
  const ambiguous =
    /\b(?:maybe|possibly|unclear|unconfirmed|unsure|if there is|hypothetical)\b/.test(
      active,
    ) ||
    (severe && (isolated || quiet)) ||
    (limited && quiet) ||
    (!severe && [team, webhook, reply].filter(Boolean).length > 1);
  const confirmedAction =
    severe ||
    quiet ||
    webhook ||
    team ||
    reply ||
    (!limited && (recovered || drill));
  const confident =
    !!marker &&
    !ambiguous &&
    confirmedAction &&
    (severe || limited || routine || recovered || drill || quiet);
  if (!confident)
    evidence.push(ambiguous ? "Conflicting signals" : "Insufficient evidence");
  const reason =
    severe && wide
      ? `The report indicates a widespread ${threat ? "security threat" : "disruption"} in ${area.toLowerCase()}. Verify current impact before escalating.`
      : `${cause} in ${area.toLowerCase()}. ${channel}.`;
  return {
    proposal: {
      kind,
      priority,
      action,
      title: `${area} · ${cause}`,
      reason,
      message,
    },
    confident,
    evidence,
  };
}

// This policy only receives the incident and a validated model reply. If the model
// fails, the caller records a miss instead of reporting a model-free success.
export function combine<
  T extends { kind: string; priority: string; action: string },
>(decision: Decision, model: T) {
  if (decision.confident) return { ...model, ...decision.proposal };
  return decision.evidence[0] === "Source unclear"
    ? model
    : { ...model, kind: decision.proposal.kind };
}
