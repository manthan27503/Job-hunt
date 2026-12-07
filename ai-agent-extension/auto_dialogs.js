// auto_dialogs.js - MAIN world handler so native window.confirm / window.alert
// (e.g. Keka's "Do you want to overwrite the existing data with the data extracted from the uploaded resume?")
// never freeze the browser tab and always select OK / Yes during automation.
(function () {
  if (window.__autopilotDialogHooked) return;
  window.__autopilotDialogHooked = true;

  const AUTO_ACCEPT_RX = /\b(overwrite\s+(the\s+)?existing\s+data|extracted\s+from\s+(the\s+)?(uploaded\s+)?resume|parse\s+(your\s+)?resume|auto[- ]?fill|replace\s+existing\s+(data|fields|answers)|apply\s+extracted\s+data|populate\s+from\s+resume)\b/i;
  const origConfirm = window.confirm.bind(window);
  const origAlert = window.alert.bind(window);
  window.__autopilotOrigConfirm = origConfirm;
  window.__autopilotOrigAlert = origAlert;
  window.__autopilotAutoAcceptedDialogs = window.__autopilotAutoAcceptedDialogs || [];

  function shouldAutoAccept(message) {
    const text = String(message || "");
    // Only auto-accept dialogs matching known-safe patterns (resume overwrite confirmations).
    // Do NOT auto-accept based solely on autopilotActive flag — that would swallow
    // destructive confirmations like "Delete account?" or "Cancel application?".
    return AUTO_ACCEPT_RX.test(text);
  }

  function recordDialog(kind, message) {
    const entry = { kind, message: String(message || ""), accepted: true, ts: Date.now() };
    window.__autopilotAutoAcceptedDialogs.push(entry);
    if (window.__autopilotAutoAcceptedDialogs.length > 50) {
      window.__autopilotAutoAcceptedDialogs.shift();
    }
    try {
      window.dispatchEvent(new CustomEvent("autopilot:dialog-accepted", { detail: entry }));
    } catch (e) {}
  }

  window.confirm = function (message) {
    if (shouldAutoAccept(message)) {
      recordDialog("confirm", message);
      return true;
    }
    return origConfirm(message);
  };

  window.alert = function (message) {
    if (shouldAutoAccept(message)) {
      recordDialog("alert", message);
      return;
    }
    return origAlert(message);
  };
})();
