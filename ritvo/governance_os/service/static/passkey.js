"use strict";
// The browser's side of the passkey ceremonies (docs/SPEC.md section 6.7).
(function () {
  const b64uToBuf = (text) => {
    const pad = "=".repeat((4 - (text.length % 4)) % 4);
    const raw = atob((text + pad).replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(raw, (c) => c.charCodeAt(0)).buffer;
  };
  const bufToB64u = (buffer) => {
    const raw = String.fromCharCode(...new Uint8Array(buffer));
    return btoa(raw).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  };
  const say = (text) => { const m = document.getElementById("message"); if (m) m.textContent = text; };
  const post = async (path, body) => {
    const response = await fetch(path, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    let data = {};
    try { data = await response.json(); } catch (e) { data = {}; }
    return { ok: response.ok, data };
  };
  const requestOptions = (o) => ({
    publicKey: {
      ...o,
      challenge: b64uToBuf(o.challenge),
      allowCredentials: (o.allowCredentials || []).map((c) => ({ ...c, id: b64uToBuf(c.id) })),
    },
  });
  const creationOptions = (o) => ({
    publicKey: {
      ...o,
      challenge: b64uToBuf(o.challenge),
      user: { ...o.user, id: b64uToBuf(o.user.id) },
      excludeCredentials: (o.excludeCredentials || []).map((c) => ({ ...c, id: b64uToBuf(c.id) })),
    },
  });
  const assertion = (cred) => ({
    id: cred.id, rawId: bufToB64u(cred.rawId), type: cred.type,
    response: {
      clientDataJSON: bufToB64u(cred.response.clientDataJSON),
      authenticatorData: bufToB64u(cred.response.authenticatorData),
      signature: bufToB64u(cred.response.signature),
      userHandle: cred.response.userHandle ? bufToB64u(cred.response.userHandle) : null,
    },
  });
  const attestation = (cred) => ({
    id: cred.id, rawId: bufToB64u(cred.rawId), type: cred.type,
    response: {
      clientDataJSON: bufToB64u(cred.response.clientDataJSON),
      attestationObject: bufToB64u(cred.response.attestationObject),
      transports: cred.response.getTransports ? cred.response.getTransports() : [],
    },
  });
  const refused = (data) => "Refused: " + (data.error || "unknown");

  async function login() {
    const start = await post("/ui/login/options", {});
    if (!start.ok) return say(refused(start.data));
    const cred = await navigator.credentials.get(requestOptions(start.data.options));
    const done = await post("/ui/login/verify", { challenge_id: start.data.challenge_id, credential: assertion(cred) });
    if (!done.ok) return say(refused(done.data));
    window.location.reload();
  }

  async function enrol(form) {
    const person = form.elements.person.value.trim();
    const code = form.elements.code.value.trim();
    const start = await post("/ui/enrol/options", { person, code });
    if (!start.ok) return say(refused(start.data));
    const cred = await navigator.credentials.create(creationOptions(start.data.options));
    const done = await post("/ui/enrol/verify", {
      person, code, challenge_id: start.data.challenge_id, credential: attestation(cred),
    });
    say(done.ok ? "Passkey registered. Open /approvals to sign in." : refused(done.data));
  }

  async function decide(outcome) {
    const article = document.querySelector("article.ask");
    const form = document.getElementById("decision");
    const rationale = form.elements.rationale.value;
    const path = "/ui/asks/" + encodeURIComponent(article.dataset.escalationId);
    const start = await post(path + "/challenge", { outcome, rationale });
    if (!start.ok) return say(refused(start.data));
    const cred = await navigator.credentials.get(requestOptions(start.data.options));
    const done = await post(path + "/decide", {
      outcome, rationale, challenge_id: start.data.challenge_id, credential: assertion(cred),
    });
    say(done.ok ? "Recorded: " + done.data.state : refused(done.data));
    if (done.ok) document.getElementById("decision").remove();
  }

  const guard = (work) => (...args) =>
    Promise.resolve(work(...args)).catch(() => say("The passkey step did not finish."));

  document.addEventListener("click", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLElement)) return;
    if (target.id === "login") guard(login)();
    else if (target.id === "logout") guard(async () => { await post("/ui/logout", {}); window.location.reload(); })();
    else if (target.dataset.decide) guard(decide)(target.dataset.decide);
  });
  document.addEventListener("submit", (event) => {
    if (event.target && event.target.id === "enrol") {
      event.preventDefault();
      guard(enrol)(event.target);
    }
  });
})();
