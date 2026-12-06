// Presentation only. Python parity fixtures cover bridge and push previews too.
const NOTICE = /^\W{0,4}(?:Hermes is (?:shutting down|restarting)\b|Restarting gateway\b|Gateway (?:online|restarted)\b|Hermes gateway (?:is back online|restarted)\b|First-time tip\s*[—-])/i;
const INTRO = /^I'm Hermes, your assistant here [—-] I can find things, run tasks, and keep track of work for you\. Typing \/help shows the commands you can use\.$/;
const INTERRUPT = /^Operation interrupted(?:\.|:\s+[^\n]+|\s+during\s+[^\n]+)$/;
const FAILURE = /^(?:The model provider (?:rejected|reports|is rate-limiting|is overloaded|had an internal error|did not answer|does not know|refused|returned an error)|The connection to (?:the model provider |[^\n]{1,80}? kept dropping while the model was writing)|The conversation is too long |This conversation \(including attachments\)|This conversation is too long |The request (?:was too large|failed)|Your custom model endpoint |The local model server |A firewall\/CDN |Hermes (?:hit an internal error|could not start the assistant|couldn't shrink)|Could not reopen that session|Session storage (?:is unavailable|could not be written)|The disk is full|History changed during this turn|I ran out of steps for this turn|[^\n]{1,100} didn't produce a reply this time)/;

export function failureText(text) {
  const value = String(text || "").trim();
  if (!FAILURE.test(value)) return value;
  const lower = value.toLowerCase();
  if (["not saved", "could not save", "storage", "disk is full"].some((x) => lower.includes(x)))
    return "Your message or reply could not be saved. The person who manages this setup needs to check it before you continue.";
  if (["too long", "too large", "shrink"].some((x) => lower.includes(x)))
    return "This chat is too long to continue. Start a new chat using the menu; your existing chat stays available.";
  if (["api key", "credentials", "no credit", "account policy", "could not start", "model_not_found"].some((x) => lower.includes(x)))
    return "The assistant is unavailable because of a setup or account problem. The person who manages this setup needs to check it.";
  if (lower.includes("ran out of steps")) return "The work stopped before it finished. Send “continue” to keep going.";
  if (lower.includes("content policy") || lower.includes("refused this request")) return "This request could not be answered. Try rephrasing it.";
  return "The assistant could not finish this reply. Wait a moment and send your message again. If it keeps happening, the person who manages this setup needs to check it.";
}

// A turn that failed with no reply text: Hermes' raw error can be anything (provider JSON, a stack line), so it is
// shown only through the wording above, never as is. An error the wording does not know reads as the general one.
export function turnFailureText(error) {
  const value = String(error || "").trim();
  if (FAILURE.test(value)) return failureText(value);
  return "The assistant could not finish this reply. Wait a moment and send your message again. If it keeps happening, the person who manages this setup needs to check it.";
}

const DIRECTIVE_PREFIX = "[[mini:";
const DIRECTIVE_MAX_LEN = 240;
const DIRECTIVE_TAG_RE = /^\[\[mini:(activity|task)\s+([\s\S]+?)\]\]$/i;
const DIRECTIVE_STRIP_RE = /\[\[mini:(?:activity|task)\s+[\s\S]+?\]\](?:\r?\n)?/gi;

function cleanDirectiveText(raw, maxLen = 110) {
  let text = String(raw || "").replace(/\s+/g, " ").trim();
  text = text.replace(/^["'`*_\s]+|["'`*_\s]+$/g, "");
  text = text.replace(/[.…]+$/, "").trim();
  if (text.length > maxLen) {
    const cut = text.slice(0, maxLen);
    const sp = cut.lastIndexOf(" ");
    text = (sp > 20 ? cut.slice(0, sp) : cut).trim();
  }
  return text;
}

function partialDirectivePrefixLen(text) {
  const lower = text.toLowerCase();
  const maxCheck = Math.min(lower.length, DIRECTIVE_PREFIX.length - 1);
  for (let k = maxCheck; k > 0; k -= 1) {
    if (DIRECTIVE_PREFIX.startsWith(lower.slice(lower.length - k))) return k;
  }
  return 0;
}

export function createDirectiveParser() {
  let buf = "";
  let trimLeadingNl = false;

  function feed(chunk) {
    if (!chunk) return { text: "", directives: [] };
    buf += String(chunk);
    const out = [];
    const directives = [];

    while (buf) {
      if (trimLeadingNl) {
        if (buf.startsWith("\r\n")) {
          buf = buf.slice(2);
          trimLeadingNl = false;
          continue;
        }
        if (buf.startsWith("\n")) {
          buf = buf.slice(1);
          trimLeadingNl = false;
          continue;
        }
        if (buf.startsWith("\r")) break;
        trimLeadingNl = false;
      }

      const lower = buf.toLowerCase();
      const idx = lower.indexOf(DIRECTIVE_PREFIX);
      if (idx === -1) {
        const hold = partialDirectivePrefixLen(buf);
        if (hold) {
          out.push(buf.slice(0, buf.length - hold));
          buf = buf.slice(buf.length - hold);
        } else {
          out.push(buf);
          buf = "";
        }
        break;
      }

      if (idx > 0) {
        out.push(buf.slice(0, idx));
        buf = buf.slice(idx);
      }

      const end = buf.indexOf("]]", DIRECTIVE_PREFIX.length);
      if (end === -1) {
        if (buf.length > DIRECTIVE_MAX_LEN || buf.includes("\n")) {
          out.push(buf.slice(0, DIRECTIVE_PREFIX.length));
          buf = buf.slice(DIRECTIVE_PREFIX.length);
          continue;
        }
        break;
      }

      const rawTag = buf.slice(0, end + 2);
      const m = DIRECTIVE_TAG_RE.exec(rawTag);
      buf = buf.slice(end + 2);
      if (m) {
        const kind = m[1].toLowerCase();
        const value = cleanDirectiveText(m[2], kind === "task" ? 90 : 110);
        if (value) directives.push({ kind, value });
        trimLeadingNl = true;
        if (out.length && !out[out.length - 1].endsWith("\n") && !out[out.length - 1].trim()) {
          out[out.length - 1] = "";
        }
      } else {
        out.push(rawTag);
      }
    }

    return { text: out.join(""), directives };
  }

  function flush() {
    trimLeadingNl = false;
    const rem = buf;
    buf = "";
    return { text: rem, directives: [] };
  }

  return { feed, flush };
}

export function stripActivityDirectives(text) {
  const raw = String(text || "");
  if (!raw.toLowerCase().includes(DIRECTIVE_PREFIX)) return raw;
  return raw.replace(DIRECTIVE_STRIP_RE, "");
}

export function extractActivityDirectives(text) {
  const parser = createDirectiveParser();
  const a = parser.feed(String(text || ""));
  const b = parser.flush();
  return {
    text: (a.text + b.text).trim(),
    directives: a.directives.concat(b.directives),
  };
}

export function displayText(text, { notice = false, streaming = false } = {}) {
  const value = stripActivityDirectives(text).trim();
  if (INTERRUPT.test(value)) return "";
  if (notice && NOTICE.test(value)) return "";
  const result = [];
  const parts = value.split(/\n\s*\n/);
  let fenced = false;
  for (let i = 0; i < parts.length; i++) {
    const part = parts[i];
    const normalized = part.split(/\s+/).join(" ");
    // Hold an incomplete legacy introduction until it can be classified, so it cannot flash
    // during streaming. Keep all earlier answer paragraphs and attachment refs visible.
    const prefix = "I'm Hermes, your assistant here";
    const pending = streaming && i === parts.length - 1 &&
      (prefix.startsWith(normalized) || normalized.startsWith(prefix));
    if (!fenced && (INTRO.test(normalized) || pending ||
        (notice && /^\W{0,4}First-time tip\s*[—-]/i.test(part)))) continue;
    result.push(part);
    if ((part.match(/^\s*(?:```|~~~)/gm) || []).length % 2) fenced = !fenced;
  }
  return failureText(result.join("\n\n"));
}
