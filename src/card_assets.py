"""Card-template assets for Sheets2Anki: CSS, HTML, and JavaScript string
constants for the study timer, reverse-card indicator, and AI Help/Ask/Checker
buttons.

Pure string constants — the model-building functions in templates_and_definitions
compose these into note-type templates."""

CARD_SHOW_ALLWAYS_TEMPLATE = """
<b>➡️ {field_name}</b><br>
{{{{{field_value}}}}}<br><br>
"""

CARD_SHOW_HIDE_TEMPLATE = """
{{{{#{field_value}}}}}
<b>➡️ {field_name}</b><br>
{{{{{field_value}}}}}<br><br>
{{{{/{field_value}}}}}
"""

MARKERS_TEMPLATE = """
<h2 style="color: orange; text-align: center; margin-bottom: 0;">{text}</h2>
<div style="text-align: center; font-size: 0.8em; color: gray;">{observation}</div>
<hr>
"""

# =============================================================================
# TIMER FEATURE - CSS AND JAVASCRIPT
# =============================================================================

# Timer CSS styling - Between Sections (inline, centered)
TIMER_CSS_BETWEEN_SECTIONS = """
<style>
.sheets2anki-timer {
  display: block;
  width: fit-content;
  margin: 10px auto;
  padding: 8px 16px;
  background: rgba(0, 0, 0, 0.75);
  color: #5BA3E0;
  font-family: 'Courier New', Consolas, monospace;
  font-size: 18px;
  font-weight: bold;
  border-radius: 8px;
  text-align: center;
  user-select: none;
  pointer-events: none;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.3);
}
.sheets2anki-timer::before {
  content: '⏱️ ';
}
.sheets2anki-timer-frozen::before {
  content: '🏁 ';
}
</style>
"""

# Timer CSS styling - Top Middle (fixed position)
TIMER_CSS_TOP_MIDDLE = """
<style>
/* Add padding to prevent timer from covering content */
body {
  padding-top: 50px;
}
.sheets2anki-timer {
  position: fixed;
  top: 10px;
  left: 50%;
  transform: translateX(-50%);
  padding: 8px 16px;
  background: rgba(0, 0, 0, 0.75);
  color: #5BA3E0;
  font-family: 'Courier New', Consolas, monospace;
  font-size: 18px;
  font-weight: bold;
  border-radius: 8px;
  z-index: 9999;
  user-select: none;
  pointer-events: none;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.3);
}
.sheets2anki-timer::before {
  content: '⏱️ ';
}
.sheets2anki-timer-frozen::before {
  content: '🏁 ';
}
</style>
"""

# Default timer CSS (for backward compatibility)
TIMER_CSS = TIMER_CSS_BETWEEN_SECTIONS

# =============================================================================
# REVERSE CARD INDICATOR - CSS
# =============================================================================

# Reverse Card Indicator CSS
REVERSE_INDICATOR_CSS = """
<style>
.reverse-card-indicator {
  display: block;
  width: fit-content;
  margin: 0 auto 20px auto;
  padding: 10px 20px;
  background: linear-gradient(135deg, #4A90D9 0%, #357ABD 100%);
  color: #ffffff;
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
  font-size: 14px;
  font-weight: 600;
  border-radius: 20px;
  text-align: center;
  box-shadow: 0 3px 10px rgba(74, 144, 217, 0.3);
  letter-spacing: 0.5px;
  text-transform: uppercase;
}
.reverse-card-indicator::before {
  content: '🔄 ';
  font-size: 16px;
}
</style>
"""

# Reverse Card Indicator HTML
REVERSE_INDICATOR_HTML = '<div class="reverse-card-indicator">Reverse Card</div>'

# Timer JavaScript for FRONT side (starts timer)
TIMER_JS_FRONT = """
<script>
(function() {
  // Start timer when front side loads
  var startTime = Date.now();
  sessionStorage.setItem('sheets2anki_timer_start', startTime.toString());
  sessionStorage.removeItem('sheets2anki_timer_elapsed');

  var timerEl = document.getElementById('sheets2anki-timer');
  if (!timerEl) return;

  function formatTime(ms) {
    var totalSeconds = Math.floor(ms / 1000);
    var minutes = Math.floor(totalSeconds / 60);
    var seconds = totalSeconds % 60;
    return (minutes < 10 ? '0' : '') + minutes + ':' + (seconds < 10 ? '0' : '') + seconds;
  }

  function updateTimer() {
    var elapsed = Date.now() - startTime;
    timerEl.textContent = formatTime(elapsed);
  }

  // Update immediately and then every second, as long as this card is shown
  updateTimer();
  var intervalId = setInterval(function() {
    if (timerEl.isConnected) {
      updateTimer();
    } else {
      clearInterval(intervalId);
    }
  }, 1000);

  // Store interval ID for potential cleanup
  window.sheets2ankiTimerInterval = intervalId;
})();
</script>
"""

# Timer JavaScript for BACK side (shows frozen time)
TIMER_JS_BACK = """
<script>
(function() {
  var timerEl = document.getElementById('sheets2anki-timer');
  if (!timerEl) return;

  // Clear any running interval from front side
  if (window.sheets2ankiTimerInterval) {
    clearInterval(window.sheets2ankiTimerInterval);
  }

  // Change emoji to 🏁 to indicate frozen/finished state
  timerEl.classList.add('sheets2anki-timer-frozen');

  var startTimeStr = sessionStorage.getItem('sheets2anki_timer_start');
  if (startTimeStr) {
    // Anki also shows the answer again, for example after the note was edited.
    var elapsed = sessionStorage.getItem('sheets2anki_timer_elapsed');
    if (elapsed === null) {
      elapsed = Date.now() - parseInt(startTimeStr, 10);
      sessionStorage.setItem('sheets2anki_timer_elapsed', elapsed);
    }

    function formatTime(ms) {
      var totalSeconds = Math.floor(ms / 1000);
      var minutes = Math.floor(totalSeconds / 60);
      var seconds = totalSeconds % 60;
      return (minutes < 10 ? '0' : '') + minutes + ':' + (seconds < 10 ? '0' : '') + seconds;
    }

    timerEl.textContent = formatTime(elapsed);
  } else {
    timerEl.textContent = '--:--';
  }
})();
</script>
"""

# Timer HTML element
TIMER_HTML = '<div id="sheets2anki-timer" class="sheets2anki-timer">00:00</div>'

# =============================================================================
# AI HELP BUTTON - CSS, HTML AND JAVASCRIPT
# =============================================================================

# AI Help Button CSS
AI_HELP_CSS = """
<style>
/* Theme variables - defaults to dark mode */
:root {
  --ai-bg: #1e1e1e;
  --ai-bg-secondary: #2d2d2d;
  --ai-text: #e0e0e0;
  --ai-text-muted: #888;
  --ai-border: #404040;
  --ai-accent: #5BA3E0;
  --ai-accent-secondary: #4A90D9;
  --ai-code-bg: #333;
  --ai-code-text: #f8f8f2;
  --ai-error: #ff6b6b;
  --ai-error-bg: rgba(255, 107, 107, 0.1);
  --ai-overlay: rgba(0, 0, 0, 0.7);
  --ai-shadow: rgba(0, 0, 0, 0.5);
}

/* Light mode overrides */
@media (prefers-color-scheme: light) {
  :root {
    --ai-bg: #ffffff;
    --ai-bg-secondary: #f5f5f5;
    --ai-text: #1a1a1a;
    --ai-text-muted: #666;
    --ai-border: #e0e0e0;
    --ai-accent: #4A90D9;
    --ai-accent-secondary: #357ABD;
    --ai-code-bg: #f0f0f0;
    --ai-code-text: #333;
    --ai-error: #e53e3e;
    --ai-error-bg: rgba(229, 62, 62, 0.1);
    --ai-overlay: rgba(0, 0, 0, 0.5);
    --ai-shadow: rgba(0, 0, 0, 0.2);
  }
}

/* Anki's own night mode */
.night_mode,
.nightMode {
  --ai-bg: #1e1e1e;
  --ai-bg-secondary: #2d2d2d;
  --ai-text: #e0e0e0;
  --ai-text-muted: #888;
  --ai-border: #404040;
  --ai-accent: #5BA3E0;
  --ai-accent-secondary: #4A90D9;
  --ai-code-bg: #333;
  --ai-code-text: #f8f8f2;
  --ai-error: #ff6b6b;
  --ai-error-bg: rgba(255, 107, 107, 0.1);
}

.ai-help-container {
  display: flex;
  flex-direction: column;
  align-items: center;
  margin: 20px 0;
  padding: 10px;
}

.ai-buttons-row {
  display: flex;
  gap: 12px;
  align-items: center;
  flex-wrap: wrap;
  justify-content: center;
}

.ai-help-button {
  background: linear-gradient(135deg, var(--ai-accent) 0%, var(--ai-accent-secondary) 100%);
  color: white;
  border: none;
  border-radius: 25px;
  padding: 12px 28px;
  font-size: 14px;
  font-weight: bold;
  cursor: pointer;
  box-shadow: 0 4px 15px rgba(102, 126, 234, 0.4);
  transition: all 0.3s ease;
  display: flex;
  align-items: center;
  gap: 8px;
}

.ai-help-button:hover {
  transform: translateY(-2px);
  box-shadow: 0 6px 20px rgba(102, 126, 234, 0.6);
}

.ai-help-button:active {
  transform: translateY(0);
}

.ai-help-button.loading {
  opacity: 0.7;
  cursor: wait;
}

.ai-ask-button {
  background: linear-gradient(135deg, #f59e0b 0%, #d97706 100%);
  color: white;
  border: none;
  border-radius: 25px;
  padding: 12px 28px;
  font-size: 14px;
  font-weight: bold;
  cursor: pointer;
  box-shadow: 0 4px 15px rgba(245, 158, 11, 0.4);
  transition: all 0.3s ease;
  display: flex;
  align-items: center;
  gap: 8px;
}

.ai-ask-button:hover {
  transform: translateY(-2px);
  box-shadow: 0 6px 20px rgba(245, 158, 11, 0.6);
}

.ai-ask-button:active {
  transform: translateY(0);
}

.ai-ask-button.loading {
  opacity: 0.7;
  cursor: wait;
}

.ai-checker-button {
  background: linear-gradient(135deg, #10b981 0%, #059669 100%);
  color: white;
  border: none;
  border-radius: 25px;
  padding: 12px 28px;
  font-size: 14px;
  font-weight: bold;
  cursor: pointer;
  box-shadow: 0 4px 15px rgba(16, 185, 129, 0.4);
  transition: all 0.3s ease;
  display: flex;
  align-items: center;
  gap: 8px;
}

.ai-checker-button:hover {
  transform: translateY(-2px);
  box-shadow: 0 6px 20px rgba(16, 185, 129, 0.6);
}

.ai-checker-button:active {
  transform: translateY(0);
}

.ai-checker-button.loading {
  opacity: 0.7;
  cursor: wait;
}

.ai-checker-button .spinner {
  display: none;
  width: 16px;
  height: 16px;
  border: 2px solid rgba(255,255,255,0.3);
  border-radius: 50%;
  border-top-color: white;
  animation: spin 1s linear infinite;
}

.ai-checker-button.loading .spinner {
  display: inline-block;
}

.ai-checker-button.loading .btn-text {
  display: none;
}

.ai-help-button .spinner {
  display: none;
  width: 16px;
  height: 16px;
  border: 2px solid rgba(255,255,255,0.3);
  border-radius: 50%;
  border-top-color: white;
  animation: spin 1s linear infinite;
}

.ai-help-button.loading .spinner {
  display: inline-block;
}

.ai-help-button.loading .btn-text {
  display: none;
}

@keyframes spin {
  to { transform: rotate(360deg); }
}

/* AI Ask Input Modal */
.ai-ask-input-modal {
  display: none;
  position: fixed;
  top: 0;
  left: 0;
  width: 100%;
  height: 100%;
  background: var(--ai-overlay);
  z-index: 10001;
  justify-content: center;
  align-items: center;
}

.ai-ask-input-modal.show {
  display: flex;
}

.ai-ask-input-content {
  background: var(--ai-bg);
  color: var(--ai-text);
  border-radius: 16px;
  padding: 24px;
  max-width: 90%;
  width: 500px;
  box-shadow: 0 10px 40px var(--ai-shadow);
  border: 1px solid var(--ai-border);
  box-sizing: border-box;
}

.ai-ask-input-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 16px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--ai-border);
}

.ai-ask-input-title {
  font-size: 18px;
  font-weight: bold;
  color: #f59e0b;
}

.ai-ask-input-close {
  margin: 0;
  background: none;
  border: none;
  color: var(--ai-text-muted);
  font-size: 24px;
  cursor: pointer;
  padding: 4px 8px;
  border-radius: 4px;
}

.ai-ask-input-close:hover {
  background: var(--ai-bg-secondary);
  color: var(--ai-text);
}

.ai-ask-textarea {
  width: 100%;
  min-height: 100px;
  padding: 12px;
  background: var(--ai-bg-secondary);
  color: var(--ai-text);
  border: 1px solid var(--ai-border);
  border-radius: 8px;
  font-size: 14px;
  font-family: inherit;
  resize: vertical;
  box-sizing: border-box;
  margin-bottom: 12px;
}

.ai-ask-textarea:focus {
  outline: none;
  border-color: #f59e0b;
}

.ai-ask-textarea::placeholder {
  color: var(--ai-text-muted);
}

.ai-ask-submit {
  margin: 0;
  background: linear-gradient(135deg, #f59e0b 0%, #d97706 100%);
  color: white;
  border: none;
  border-radius: 20px;
  padding: 12px 24px;
  font-size: 15px;
  font-weight: bold;
  cursor: pointer;
  width: 100%;
  box-sizing: border-box;
  transition: all 0.3s ease;
}

.ai-ask-submit:hover {
  box-shadow: 0 4px 15px rgba(245, 158, 11, 0.5);
}

/* AI Help Response Modal (for desktop) */
.ai-help-modal {
  display: none;
  position: fixed;
  top: 0;
  left: 0;
  width: 100%;
  height: 100%;
  background: var(--ai-overlay);
  z-index: 10000;
  justify-content: center;
  align-items: center;
}

.ai-help-modal.show {
  display: flex;
}

.ai-help-modal-content {
  background: var(--ai-bg);
  color: var(--ai-text);
  border-radius: 16px;
  padding: 24px;
  max-width: 90%;
  max-height: 80%;
  overflow-y: auto;
  box-shadow: 0 10px 40px var(--ai-shadow);
  position: relative;
  border: 1px solid var(--ai-border);
}

.ai-help-modal-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 16px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--ai-border);
}

.ai-help-modal-title {
  font-size: 18px;
  font-weight: bold;
  color: var(--ai-accent);
}

.ai-help-modal-close {
  margin: 0;
  background: none;
  border: none;
  color: var(--ai-text-muted);
  font-size: 24px;
  cursor: pointer;
  padding: 4px 8px;
  border-radius: 4px;
}

.ai-help-modal-close:hover {
  background: var(--ai-bg-secondary);
  color: var(--ai-text);
}

.ai-help-modal-body {
  line-height: 1.7;
  font-size: 14px;
  color: var(--ai-text);
  text-align: center;
}

.ai-help-modal-body h2,
.ai-help-modal-body h3,
.ai-help-modal-body h4 {
  color: var(--ai-accent);
  margin: 16px 0 8px 0;
}

.ai-help-modal-body h2 { font-size: 18px; }
.ai-help-modal-body h3 { font-size: 16px; }
.ai-help-modal-body h4 { font-size: 15px; }

.ai-help-modal-body p { margin: 8px 0; }
.ai-help-modal-body li { margin: 4px 0; }

.ai-help-modal-body code {
  background: var(--ai-code-bg);
  padding: 2px 6px;
  border-radius: 4px;
  font-family: monospace;
  color: var(--ai-code-text);
}

.ai-help-modal-body strong { color: var(--ai-text); font-weight: 600; }
.ai-help-modal-body hr { border: none; border-top: 1px solid var(--ai-border); margin: 16px 0; }

.ai-help-error {
  color: var(--ai-error);
  padding: 12px;
  background: var(--ai-error-bg);
  border-radius: 8px;
  text-align: center;
  white-space: pre-line;
}

/* Usage info - vertical layout */
.ai-help-usage {
  margin-top: 20px;
  padding-top: 12px;
  border-top: 1px solid var(--ai-border);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--ai-text-muted);
}

.ai-help-usage span {
  display: flex;
  align-items: center;
  gap: 6px;
}

/* Inline response area (for mobile) */
.ai-help-inline {
  display: none;
  box-sizing: border-box;
  width: 100%;
  max-width: 600px;
  overflow-x: auto;
  margin-top: 15px;
  padding: 16px;
  background: var(--ai-bg);
  border: 1px solid var(--ai-border);
  border-radius: 12px;
  line-height: 1.7;
  font-size: 14px;
  color: var(--ai-text);
  box-shadow: 0 4px 12px var(--ai-shadow);
  text-align: center;
}

.ai-help-inline.show {
  display: block;
}

.ai-help-inline h2,
.ai-help-inline h3,
.ai-help-inline h4 {
  color: var(--ai-accent);
  margin: 16px 0 8px 0;
}

.ai-help-inline h2 { font-size: 18px; }
.ai-help-inline h3 { font-size: 16px; }
.ai-help-inline h4 { font-size: 15px; }

.ai-help-inline p { margin: 8px 0; }
.ai-help-inline li { margin: 4px 0; }

.ai-help-inline code {
  background: var(--ai-code-bg);
  padding: 2px 6px;
  border-radius: 4px;
  font-family: monospace;
  color: var(--ai-code-text);
}

.ai-help-inline strong { color: var(--ai-text); font-weight: 600; }
.ai-help-inline hr { border: none; border-top: 1px solid var(--ai-border); margin: 16px 0; }

.ai-help-inline .ai-help-error {
  color: var(--ai-error);
  padding: 12px;
  background: var(--ai-error-bg);
  border-radius: 8px;
  text-align: center;
}

/* A list and a block of code start at the left, although other text is centered. */
.ai-help-modal-body ul,
.ai-help-modal-body ol,
.ai-help-inline ul,
.ai-help-inline ol {
  width: fit-content;
  margin: 8px auto;
  padding-left: 1.5em;
  text-align: left;
}

.ai-help-modal-body li > ul,
.ai-help-modal-body li > ol,
.ai-help-inline li > ul,
.ai-help-inline li > ol {
  margin: 0;
}

.ai-help-modal-body pre,
.ai-help-inline pre {
  margin: 8px 0;
  padding: 10px 12px;
  overflow-x: auto;
  text-align: left;
  background: var(--ai-code-bg);
  border-radius: 6px;
}

.ai-help-modal-body pre code,
.ai-help-inline pre code {
  padding: 0;
  background: none;
}

/* Base Table Styles */
.ai-help-modal-body table,
.ai-help-inline table {
  width: 100%;
  border-collapse: collapse;
  margin: 16px 0;
  font-size: 14px;
}

.ai-help-modal-body th,
.ai-help-inline th {
  background: var(--ai-bg-secondary);
  color: var(--ai-accent);
  font-weight: bold;
  text-align: center;
  padding: 10px 12px;
  border: 1px solid var(--ai-border);
}

.ai-help-modal-body td,
.ai-help-inline td {
  padding: 8px 12px;
  border: 1px solid var(--ai-border);
  color: var(--ai-text);
}

.ai-help-modal-body tr:nth-child(even),
.ai-help-inline tr:nth-child(even) {
  background: rgba(128, 128, 128, 0.05);
}

.ai-help-modal-body tr:hover,
.ai-help-inline tr:hover {
  background: rgba(128, 128, 128, 0.1);
}

</style>
"""

# AI Help Button HTML
AI_HELP_BUTTON_HTML = """
<div class="ai-help-container">
  <div class="ai-buttons-row">
    <button id="ai-help-btn" class="ai-help-button" onclick="requestAIHelp()">
      <span class="btn-text">🤖 AI Help</span>
      <span class="spinner"></span>
    </button>
    <button id="ai-ask-btn" class="ai-ask-button" onclick="openAIAskInput()">
      <span class="btn-text">💬 AI Ask</span>
      <span class="spinner"></span>
    </button>
    <button id="ai-checker-btn" class="ai-checker-button" onclick="requestAIChecker()">
      <span class="btn-text">🔍 AI Checker</span>
      <span class="spinner"></span>
    </button>
  </div>
  <div id="ai-help-inline" class="ai-help-inline"></div>
</div>

<div id="ai-ask-input-modal" class="ai-ask-input-modal" onclick="closeAIAskInput(event)">
  <div class="ai-ask-input-content" onclick="event.stopPropagation()">
    <div class="ai-ask-input-header">
      <span class="ai-ask-input-title">💬 AI Ask</span>
      <button class="ai-ask-input-close" onclick="closeAIAskInput()">&times;</button>
    </div>
    <textarea id="ai-ask-textarea" class="ai-ask-textarea" placeholder="Type your question here..."></textarea>
    <button class="ai-ask-submit" onclick="submitAIAsk()" title="Ctrl+Enter">Send Question</button>
  </div>
</div>

<div id="ai-help-modal" class="ai-help-modal" onclick="closeAIHelpModal(event)">
  <div class="ai-help-modal-content" onclick="event.stopPropagation()">
    <div class="ai-help-modal-header">
      <span class="ai-help-modal-title">🤖 AI Help</span>
      <button class="ai-help-modal-close" onclick="closeAIHelpModal()">&times;</button>
    </div>
    <div id="ai-help-modal-body" class="ai-help-modal-body">
      Loading...
    </div>
  </div>
</div>
"""

# =============================================================================
# AI BUTTONS - JAVASCRIPT
# =============================================================================
#
# One script for all cards: ``_AI_JS_CORE`` plus the function ``send``, which is the only
# difference between the two variants. On a computer the add-on asks the AI; where the
# add-on does not run (AnkiMobile, AnkiDroid, AnkiWeb), the card has to do it itself.
#
# Never write two opening braces in a row here: Anki would look for a field.

_AI_JS_CORE = r"""
var KINDS = {
  help: {button: 'ai-help-btn', title: '🤖 AI Help'},
  ask: {button: 'ai-ask-btn', title: '💬 AI Ask'},
  checker: {button: 'ai-checker-btn', title: '🔍 AI Checker'}
};
var lastKind = 'help';
var pressedElement = null;

function byId(id) {
  return document.getElementById(id);
}

function newElement(tag, text, className) {
  var element = document.createElement(tag);
  element.textContent = text;
  if (className) element.className = className;
  return element;
}

// ---------- What the card says ----------

// Takes the text of the card. This happens whenever a card is shown, because Anki shows
// all of them in the same page, and before an answer of the AI can be on that page.
function captureOriginalContent() {
  // The AI must never see the sanity check. Our buttons and the timer are no content.
  var sanityCheck = document.querySelector('.sanity-check-container');
  var originalDisplay = sanityCheck ? sanityCheck.style.display : '';
  if (sanityCheck) sanityCheck.style.display = 'none';
  var showControls = hideControls();
  var text = document.body.innerText;
  showControls();
  if (sanityCheck) sanityCheck.style.display = originalDisplay;
  window._originalCardContent = text.trim();
}

function hideControls() {
  var controls = document.querySelectorAll(
    '.ai-help-container, .ai-ask-input-modal, .ai-help-modal, .sheets2anki-timer');
  var displays = [];
  for (var i = 0; i < controls.length; i++) {
    displays.push(controls[i].style.display);
    controls[i].style.display = 'none';
  }
  return function() {
    for (var i = 0; i < controls.length; i++) controls[i].style.display = displays[i];
  };
}

function collectCardContent() {
  // The text taken when the card was shown, never the page as it is now
  return window._originalCardContent;
}

// ---------- Requests ----------

function isLoading(kind) {
  return byId(KINDS[kind].button).classList.contains('loading');
}

function setLoading(kind, loading) {
  byId(KINDS[kind].button).classList.toggle('loading', loading);
  if (kind === 'ask') {
    byId('ai-ask-textarea').disabled = loading;
    document.querySelector('.ai-ask-submit').textContent =
      loading ? 'Sending... ⏳' : 'Send Question';
  }
}

function startRequest(kind, content, question) {
  lastKind = kind;
  setLoading(kind, true);
  loadMarked();  // the answer will need it
  send({kind: kind, content: content, question: question});
}

function requestAIHelp() {
  if (!isLoading('help')) startRequest('help', collectCardContent());
}

function requestAIChecker() {
  if (!isLoading('checker')) startRequest('checker', collectCardContent());
}

function openAIAskInput() {
  byId('ai-ask-input-modal').classList.add('show');
  byId('ai-ask-textarea').focus();
}

function closeAIAskInput(event) {
  if (event && !isClickOutside(event)) return;
  byId('ai-ask-input-modal').classList.remove('show');
}

// Closes a window, unless the user has only selected text in it and let go outside.
function isClickOutside(event) {
  return event.target === event.currentTarget && event.target === pressedElement;
}

function rememberPressed(event) {
  pressedElement = event.target;
}

// While a button has the focus, Space and Enter still belong to Anki, which would take them
// for the answer to the card. So the Tab key does not lead out of the question.
function onQuestionKey(event) {
  if (event.key === 'Tab') event.preventDefault();
  if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) submitAIAsk();
}

function submitAIAsk() {
  var question = byId('ai-ask-textarea').value.trim();
  if (question && !isLoading('ask')) startRequest('ask', collectCardContent(), question);
}

// ---------- Answers ----------

// The add-on calls these two. "request" is missing if it is an older version, on another
// computer that these templates were synchronized to.
function sheets2ankiAIResponse(text, usage, request) {
  loadMarked().then(function() {
    var parts = [renderAnswer(text)].concat(usage ? describeUsage(usage) : []);
    if (endRequest(request, true)) showResult(request, parts);
  }).catch(function(error) {
    sheets2ankiAIError(error.message, request);
  });
}

function sheets2ankiAIError(error, request) {
  var message = newElement('div', '⚠️ ' + error, 'ai-help-error');
  if (endRequest(request, false)) showResult(request, [message]);
}

// Returns false if the card that asked is no longer the one on the screen.
function endRequest(request, answered) {
  if (!byId('ai-help-modal')) return false;
  if (request && request.content !== collectCardContent()) return false;
  (request ? [request.kind] : Object.keys(KINDS)).forEach(function(kind) {
    if (kind === 'ask' && isLoading(kind)) {
      closeAIAskInput();
      // After an error, the question stays there for another try.
      if (answered) byId('ai-ask-textarea').value = '';
    }
    setLoading(kind, false);
  });
  return true;
}

function showResult(request, parts) {
  var title = KINDS[request ? request.kind : lastKind].title;
  var box = byId('ai-help-modal-body');
  if (typeof pycmd === 'undefined') {
    // Phones have no room for a window: below the buttons.
    box = byId('ai-help-inline');
    parts.unshift(newElement('h3', title));
    box.classList.add('show');
  } else {
    document.querySelector('.ai-help-modal-title').textContent = title;
    byId('ai-help-modal').classList.add('show');
    document.querySelector('.ai-help-modal-content').scrollTop = 0;
  }
  box.textContent = '';
  parts.forEach(function(part) { box.appendChild(part); });
  renderMathJax(box);
}

function closeAIHelpModal(event) {
  if (event && !isClickOutside(event)) return;
  byId('ai-help-modal').classList.remove('show');
}

function describeUsage(usage) {
  var box = newElement('div', '', 'ai-help-usage');
  if (usage.truncated) {
    box.appendChild(newElement(
      'span', '⚠️ The answer is incomplete: the model reached its output limit.'));
  }
  box.appendChild(newElement(
    'span', '📊 Tokens: ' + (usage.input_tokens + usage.output_tokens) +
    ' (' + usage.input_tokens + ' in / ' + usage.output_tokens + ' out)'));
  // The price of a model may be unknown.
  if (typeof usage.cost === 'number') {
    var cost = usage.cost.toFixed(usage.cost < 0.01 ? 6 : 4);
    box.appendChild(newElement('span', '💰 Cost: $' + cost));
  }
  return box;
}

// Commands that set links or styles, or that change how formulas on later cards look
var UNSAFE_TEX = new RegExp('\\\\(href|style|class|cssId|data|mmlToken|bbox|unicode|fcolorbox|' +
  '[gex]?def|let|global|(re)?new(command|environment|tagform)|usetagform|Newextarrow|' +
  'Declare|setOptions|mathtoolsset|require)');

// Only formulas that ``copySafely`` found: MathJax must not look for others on its own.
function renderMathJax(box) {
  if (typeof MathJax === 'undefined') return;
  var formulas = [];
  box.querySelectorAll('.ai-formula').forEach(function(formula) {
    if (!UNSAFE_TEX.test(formula.textContent)) formulas.push(formula);
  });
  if (!formulas.length) return;
  if (MathJax.typesetPromise) {
    MathJax.typesetPromise(formulas);
  } else if (MathJax.Hub) {
    MathJax.Hub.Queue(['Typeset', MathJax.Hub, formulas]);
  }
}

// ---------- Answers are HTML, Markdown, or both, with formulas ----------

// Loads marked.js, which turns Markdown into HTML. The promise is kept in any case: without
// a connection the answer is shown as it is. The card itself never waits for this.
function loadMarked() {
  if (!window._sheets2ankiMarked) {
    window._sheets2ankiMarked = new Promise(function(resolve) {
      if (typeof marked !== 'undefined') {
        resolve();
        return;
      }
      var script = document.createElement('script');
      script.src = 'https://cdn.jsdelivr.net/npm/marked@9.1.6/marked.min.js';
      script.integrity = 'sha384-odPBjvtXVM/5hOYIr3A1dB+flh0c3wAT3bSesIOqEGmyUA4JoKf/YTWy0XKOYAY7';
      script.crossOrigin = 'anonymous';
      script.referrerPolicy = 'no-referrer';
      script.onload = resolve;
      script.onerror = function() {
        window._sheets2ankiMarked = null;  // so that the next request tries again
        resolve();
      };
      setTimeout(resolve, 5000);
      document.head.appendChild(script);
    });
  }
  return window._sheets2ankiMarked;
}

// Code (which has no formulas), then $$..$$, \[..\], \(..\) and $..$
var FORMULAS = /(```[\s\S]*?(?:```|$)|`[^`\n]+`|<(pre|code)\b[\s\S]*?<\/\2>)|\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|(^|[^\\$])\$([^\s$](?:[^$\n]*[^\s$])?)\$(?![\d$])/g;
// Models write this for packages that are always there.
var REQUIRE = /\\require\s*\{[^}]*\}/g;
// Models like to wrap a whole answer in HTML into a block of code.
var WRAPPED = /^\s*```(?:html|markdown|md)\s*\n((?:(?!```)[\s\S])*)```\s*$/i;
// For Markdown, indented HTML is code. Blocks of code (first part) stay as they are.
var INDENTED_HTML = /(```[\s\S]*?```)|^[ \t]+(?=<)/gm;
var HTML_BLOCK = /<(p|div|h[1-6]|ul|ol|table|br|hr|blockquote|pre)\b/i;

function renderAnswer(text) {
  text = text.replace(WRAPPED, '$1');
  // Markdown would change the formulas, so they are put back afterwards.
  var formulas = [];
  function keep(formula) {
    formulas.push(formula.replace(REQUIRE, '')
      .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&'));
    return '\uE000' + (formulas.length - 1) + '\uE001';
  }
  text = text.replace(
    FORMULAS,
    function(match, code, tag, dollars, brackets, parentheses, before, dollar) {
      if (code) return code;
      var display = dollars || brackets;
      if (display) return keep('\\[' + display + '\\]');
      return (before || '') + keep('\\(' + (parentheses || dollar) + '\\)');
    });

  var box = newElement('div', '');
  if (typeof marked === 'undefined') {
    if (!HTML_BLOCK.test(text)) box.style.whiteSpace = 'pre-line';
  } else {
    text = marked.parse(text.replace(INDENTED_HTML, function(match, code) {
      return code || '';
    }));
  }
  copySafely(new DOMParser().parseFromString(text, 'text/html').body, box, formulas);
  return box;
}

var SAFE_TAGS = ('a b blockquote br caption code dd del details div dl dt em h1 h2 h3 h4 ' +
  'h5 h6 hr i ins kbd li mark ol p pre s small span strong sub summary sup table tbody ' +
  'td tfoot th thead tr u ul').split(' ');
var SAFE_ATTRIBUTES = ['align', 'colspan', 'rowspan', 'start'];
var SAFE_STYLES = ['color', 'background-color', 'font-style', 'font-weight', 'text-align',
  'text-decoration'];
var ANKI_PAGES = new RegExp('_anki/|^/(graphs|congrats|card-info|change-notetype|deck-options|' +
  'import-anki-package|import-csv|import-page|image-occlusion|preferences|editor)(/|$)');

// The answer depends on what the card says, and a shared card can say anything. So only
// harmless elements are built anew from it: no scripts, and no images, whose addresses
// could carry what is on the card to a stranger.
function copySafely(from, to, formulas) {
  for (var node = from.firstChild; node; node = node.nextSibling) {
    var tag = node.nodeName.toLowerCase();
    if (node.nodeType === Node.TEXT_NODE) {
      // Every other part is the number of a formula.
      node.nodeValue.split(/\uE000(\d+)\uE001/).forEach(function(part, i) {
        to.appendChild(i % 2 ? newElement('span', formulas[part], 'ai-formula') :
          document.createTextNode(part));
      });
    } else if (tag === 'input' && node.type === 'checkbox') {
      to.appendChild(document.createTextNode(node.checked ? '☑' : '☐'));
    } else if (node.nodeType === Node.ELEMENT_NODE && tag !== 'script' && tag !== 'style') {
      var target = to;
      if (SAFE_TAGS.indexOf(tag) !== -1) {
        target = document.createElement(tag);
        copyAttributes(node, target);
        to.appendChild(target);
      }
      copySafely(node, target, formulas);
    }
  }
}

function copyAttributes(from, to) {
  SAFE_ATTRIBUTES.forEach(function(name) {
    if (from.hasAttribute(name)) to.setAttribute(name, from.getAttribute(name));
  });
  if (from.style) {
    SAFE_STYLES.forEach(function(name) {
      to.style.setProperty(name, from.style.getPropertyValue(name));
    });
  }
  var link = from.getAttribute('href') || '';
  if (/^(https?|mailto):/i.test(link) && !looksLikePageOfAnki(link)) {
    to.setAttribute('href', link);
  }
}

// Some versions of Anki open these in the window of the card, no matter whose they are. A
// stranger could then control Anki from there.
function looksLikePageOfAnki(link) {
  try {
    var path = decodeURIComponent(new URL(link).pathname);
  } catch (error) {
    return true;
  }
  return ANKI_PAGES.test(path);
}
"""

# Hands a request to the add-on, which is on the other side of ``pycmd``
_AI_JS_ADD_ON = r"""
function sendToAddOn(request) {
  var data = encodeURIComponent(request.content);
  if (request.kind === 'ask') data = encodeURIComponent(request.question) + '|||' + data;
  pycmd('sheets2anki_ai_' + request.kind + ':' + data);
}
"""

# Makes the requests of ``ai_service`` (keep both the same)
_AI_JS_PROVIDERS = r"""
var CONFIG = {
  service: {service_json},
  model: {model_json},
  apiKey: {api_key_json},
  price: {price_json},
  prompts: {
    help: decodeBase64('{prompt_help_b64}'),
    ask: decodeBase64('{prompt_ask_b64}'),
    checker: decodeBase64('{prompt_checker_b64}')
  }
};

// Neither HTML nor the template engine of Anki may see the text of the prompts.
function decodeBase64(data) {
  var bytes = atob(data).split('').map(function(c) { return c.charCodeAt(0); });
  return new TextDecoder().decode(new Uint8Array(bytes));
}

// Returns what a JSON document has at a path of keys and positions.
function at(data) {
  for (var i = 1; i < arguments.length && data != null; i++) data = data[arguments[i]];
  return data;
}

function joinTexts(parts) {
  return parts.map(function(part) { return part.text || ''; }).join('');
}

var PROVIDERS = {
  gemini: {
    url: 'https://generativelanguage.googleapis.com/v1beta/models/' +
      encodeURIComponent(CONFIG.model) + ':generateContent',
    headers: {'x-goog-api-key': CONFIG.apiKey},
    body: function(prompt) {
      return {contents: [{parts: [{text: prompt}]}]};
    },
    read: function(reply) {
      var parts = at(reply, 'candidates', 0, 'content', 'parts') || [];
      var stop = at(reply, 'candidates', 0, 'finishReason') || 'STOP';
      var declined = at(reply, 'promptFeedback', 'blockReason');
      if (!declined && stop !== 'STOP' && stop !== 'MAX_TOKENS') declined = stop;
      return {
        text: joinTexts(parts.filter(function(part) { return !part.thought; })),
        input: at(reply, 'usageMetadata', 'promptTokenCount'),
        output: (at(reply, 'usageMetadata', 'candidatesTokenCount') || 0) +
          (at(reply, 'usageMetadata', 'thoughtsTokenCount') || 0),
        truncated: stop === 'MAX_TOKENS',
        declined: declined
      };
    }
  },
  claude: {
    url: 'https://api.anthropic.com/v1/messages',
    headers: {
      'x-api-key': CONFIG.apiKey,
      'anthropic-version': '2023-06-01',
      'anthropic-dangerous-direct-browser-access': 'true'
    },
    body: function(prompt) {
      return {
        model: CONFIG.model,
        max_tokens: 16000,
        messages: [{role: 'user', content: prompt}]
      };
    },
    read: function(reply) {
      var stop = at(reply, 'stop_reason');
      var declined = null;
      if (stop === 'refusal') {
        declined = at(reply, 'stop_details', 'explanation') ||
          at(reply, 'stop_details', 'category') || '';
      }
      return {
        text: joinTexts((at(reply, 'content') || []).filter(function(block) {
          return block.type === 'text';
        })),
        input: at(reply, 'usage', 'input_tokens'),
        output: at(reply, 'usage', 'output_tokens'),
        truncated: stop === 'max_tokens' || stop === 'model_context_window_exceeded',
        declined: declined
      };
    }
  },
  openai: {
    url: 'https://api.openai.com/v1/chat/completions',
    headers: {'Authorization': 'Bearer ' + CONFIG.apiKey},
    body: function(prompt) {
      return {model: CONFIG.model, messages: [{role: 'user', content: prompt}]};
    },
    read: function(reply) {
      var stop = at(reply, 'choices', 0, 'finish_reason');
      var declined = at(reply, 'choices', 0, 'message', 'refusal') || null;
      if (!declined && stop === 'content_filter') declined = stop;
      return {
        text: at(reply, 'choices', 0, 'message', 'content') || '',
        input: at(reply, 'usage', 'prompt_tokens'),
        output: at(reply, 'usage', 'completion_tokens'),
        truncated: stop === 'length',
        declined: declined
      };
    }
  }
};

function buildPrompt(request) {
  var values = {card_content: request.content, question: request.question};
  var used = {};
  // In one pass: braces in the card or the question are text, not placeholders.
  var prompt = CONFIG.prompts[request.kind].replace(
    /\{\{(card_content|question)\}\}|\{(card_content|question)\}/g,
    function(match, double, single) {
      var name = double || single;
      if (values[name] === undefined) return match;
      used[name] = true;
      return values[name];
    });
  if (!used.card_content) prompt += '\n\n' + request.content;
  if (request.question !== undefined && !used.question) {
    prompt += '\n\nQuestion: ' + request.question;
  }
  return prompt;
}

// Returns the answer of the model, or throws an error that says why there is none.
function readAnswer(response, body) {
  var reply, answer;
  try {
    reply = JSON.parse(body);
    if (response.ok) answer = PROVIDERS[CONFIG.service].read(reply);
  } catch (e) {
    if (response.ok) throw new Error('The reply is not in the expected format.');
  }
  if (!response.ok) {
    var reason = at(reply, 'error', 'message') || at(reply, 0, 'error', 'message') ||
      response.statusText;
    var hint = [401, 403, 404].indexOf(response.status) === -1 ? '' :
      '\nCheck the AI settings in Anki on your computer, then synchronize.';
    throw new Error(
      'API error (' + response.status + ')' + (reason ? ': ' + reason : '') + hint);
  }
  if (answer.declined != null) {
    throw new Error(
      'The model declined to answer' + (answer.declined ? ': ' + answer.declined : '.'));
  }
  if (!answer.text.trim()) {
    throw new Error(answer.truncated ?
      'The model used up its output limit before it wrote an answer. ' +
      'Try again, or choose another model.' :
      'The model returned an empty answer.');
  }
  return answer;
}

// Does the work of the add-on, and gives the answer to the same two functions
function askProvider(request) {
  var provider = PROVIDERS[CONFIG.service];
  // A key with other characters, such as the "…" of a shortened one, cannot be sent.
  if (!provider || !CONFIG.model || !/^[!-~]+$/.test(CONFIG.apiKey)) {
    window.sheets2ankiAIError(
      'Set up AI Assistance in Anki on your computer, then synchronize.', request);
    return;
  }
  var headers = {'Content-Type': 'application/json'};
  Object.keys(provider.headers).forEach(function(name) {
    headers[name] = provider.headers[name];
  });
  fetch(provider.url, {
    method: 'POST',
    headers: headers,
    body: JSON.stringify(provider.body(buildPrompt(request)))
  }).then(function(response) {
    return response.text().then(function(body) { return readAnswer(response, body); });
  }, function(error) {
    throw new Error('Connection error: ' + error.message);
  }).then(function(answer) {
    var input = answer.input || 0;
    var output = answer.output || 0;
    var price = CONFIG.price;
    window.sheets2ankiAIResponse(answer.text, {
      input_tokens: input,
      output_tokens: output,
      cost: price && (input * price[0] + output * price[1]) / 1000000,
      truncated: answer.truncated
    }, request);
  }).catch(function(error) {
    window.sheets2ankiAIError(error.message, request);
  });
}
"""

_AI_JS_SEND_DESKTOP = r"""
var send = sendToAddOn;

// Where the add-on does not run, nobody would answer.
if (typeof pycmd === 'undefined') {
  document.querySelector('.ai-help-container').style.display = 'none';
}
"""

_AI_JS_SEND_MOBILE = r"""
var send = typeof pycmd === 'undefined' ? askProvider : sendToAddOn;
"""

# What the buttons and the add-on call
_AI_JS_START = r"""
window.requestAIHelp = requestAIHelp;
window.requestAIChecker = requestAIChecker;
window.openAIAskInput = openAIAskInput;
window.closeAIAskInput = closeAIAskInput;
window.submitAIAsk = submitAIAsk;
window.closeAIHelpModal = closeAIHelpModal;
window.sheets2ankiAIResponse = sheets2ankiAIResponse;
window.sheets2ankiAIError = sheets2ankiAIError;
byId('ai-ask-textarea').onkeydown = onQuestionKey;
byId('ai-ask-input-modal').onmousedown = rememberPressed;
byId('ai-help-modal').onmousedown = rememberPressed;
captureOriginalContent();
"""


def _ai_script(*parts: str) -> str:
    # In a function, because the page is shared with the cards of all other decks.
    return f"\n<script>\n(function() {{{''.join(parts)}}})();\n</script>\n"


# For computers only: contains no settings
AI_HELP_JS_DESKTOP = _ai_script(
    _AI_JS_CORE, _AI_JS_ADD_ON, _AI_JS_SEND_DESKTOP, _AI_JS_START
)

# For all devices: ``generate_ai_assistance_js`` fills in the settings, API key included
AI_HELP_JS_MOBILE_TEMPLATE = _ai_script(
    _AI_JS_CORE, _AI_JS_ADD_ON, _AI_JS_PROVIDERS, _AI_JS_SEND_MOBILE, _AI_JS_START
)

# Keep old constant for backward compatibility (desktop-only mode)
AI_HELP_JS = AI_HELP_JS_DESKTOP
