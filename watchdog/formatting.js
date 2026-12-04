// Copy contract: monitor/formatting.py; tests/golden/watchdog.json is authoritative.
const DASHBOARD = '<https://us.posthog.com/project/00000|Dashboard>';
const pacific = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/Los_Angeles', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: 'numeric', minute: '2-digit', hour12: true,
});

function localParts(seconds) {
  return Object.fromEntries(pacific.formatToParts(new Date(seconds * 1000))
    .map(({type, value}) => [type, value]));
}

function clock(parts) {
  return `${parts.hour}${parts.minute === '00' ? '' : `:${parts.minute}`}${parts.dayPeriod.toLowerCase()}`;
}

function stamp(seconds) {
  const parts = localParts(seconds);
  return `${parts.year}-${parts.month}-${parts.day} ${clock(parts)} PT`;
}

function duration(value) {
  const seconds = Math.max(0, Math.trunc(value));
  const units = [[Math.floor(seconds / 3600), 'h'], [Math.floor(seconds / 60) % 60, 'min'], [seconds % 60, 's']];
  return units.filter(([n]) => n).map(([n, unit]) => `${n.toLocaleString('en-US')} ${unit}`).join(' ') || '0 min';
}

const section = text => ({type: 'section', text: {type: 'mrkdwn', text}});
export function render(intent) {
  const {reasons = [], seconds_since_evaluation: elapsed} = intent.values;
  const observed = [];
  if (reasons.includes('evaluation_stopped')) {
    observed.push(`stopped checking for ${elapsed == null ? 'at least 15 min' : duration(elapsed)}`);
  }
  if (reasons.includes('persistent_delivery_failure')) observed.push("can't post alerts to Slack (15+ min)");
  const now = observed.join('; ') || 'needs attention';
  const action = intent.action ?? 'initial';
  let text;
  if (action === 'initial') {
    text = `🛠️ *Monitor issue · Eye Gel* · ${now}\nAlerts may be missed until it's fixed. <@U0EXAMPLE01> is looking into it · ${DASHBOARD} · Sent by a separate check of the monitor`;
  } else {
    const age = intent.incident_start == null || intent.time - intent.incident_start < 60
      ? null : duration(intent.time - intent.incident_start);
    if (action === 'recovery') {
      text = `✅ *Monitor issue resolved* · monitor checking and posting alerts again${age == null ? '' : ` · ${age}`}`;
    } else {
      const icon = action === 'escalation' ? '🚨' : '🛠️';
      const verb = action === 'escalation' ? 'escalated' : 'update';
      text = `${icon} *Monitor issue ${verb}* · ${now}${age == null ? '' : ` · ${age} in`}`;
    }
    if (intent.late) text += ` · delayed, checked ${clock(localParts(intent.time))} PT`;
  }
  const blocks = [section(text)];
  if (action === 'initial' && intent.late) {
    const note = `_Delayed alert about the ${stamp(intent.time)} check_`;
    text += `\n${note}`;
    blocks.push({type: 'context', elements: [{type: 'mrkdwn', text: note}]});
  }
  return {text, blocks};
}

export function renderTest() {
  const text = 'TEST: This is a test of the separate monitor check. No action is needed.';
  return {text, blocks: [section(text)]};
}
