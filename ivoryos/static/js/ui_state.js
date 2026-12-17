// Toggle visibility of line numbers
function toggleLineNumbers(save = true) {
    const show = document.getElementById('toggleLineNumbers').checked;
    document.querySelectorAll('.line-number').forEach(el => {
        el.classList.toggle('d-none', !show);
    });

    if (save) {
        localStorage.setItem('showLineNumbers', show ? 'true' : 'false');
    }
}

// Toggle visibility of Python code overlay
function toggleCodeOverlay(state = null) {
    const overlay = document.getElementById("pythonCodeOverlay");
    const checkbox = document.getElementById("showPythonCodeSwitch");

    const isVisible = overlay.classList.contains("show");
    const newState = state !== null ? state : !isVisible;

    if (newState) {
        overlay.classList.add("show");
        checkbox.checked = true;
    } else {
        overlay.classList.remove("show");
        checkbox.checked = false;
    }

    // Save state to session via PATCH
    fetch(scriptUIStateUrl, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ show_code: newState })
    });
}

// The code panel's width. It is dragged at the panel's left edge, kept in this browser for the next visit,
// and never more than the canvas's width, so the toolbox stays in sight. It is set on the page rather than
// on the panel, which is drawn again with the canvas each time a step changes.
const CODE_PANEL_WIDTH_KEY = "ivoryos.codePanelWidth";
const CODE_PANEL_FILLED_KEY = "ivoryos.codePanelFilled";
const CODE_PANEL_DEFAULT_WIDTH = 400;
const CODE_PANEL_MIN_WIDTH = 280;
const CODE_PANEL_KEY_STEP = 40;

function codePanelMaxWidth() {
    // the panel keeps to the right of the page, so it reaches as far left as the canvas does
    const canvas = document.getElementById("canvas-wrapper");
    const right = document.documentElement.clientWidth;
    const left = canvas ? canvas.getBoundingClientRect().left : 0;
    return Math.max(CODE_PANEL_MIN_WIDTH, Math.floor(right - left));
}

function codePanelWidth() {
    const saved = parseInt(localStorage.getItem(CODE_PANEL_WIDTH_KEY), 10);
    return Number.isFinite(saved) ? saved : CODE_PANEL_DEFAULT_WIDTH;
}

function codePanelFilled() {
    return localStorage.getItem(CODE_PANEL_FILLED_KEY) === "true";
}

// The width kept, or the canvas's, within what the window has room for
function shownCodePanelWidth() {
    const max = codePanelMaxWidth();
    return codePanelFilled() ? max : Math.min(Math.max(codePanelWidth(), CODE_PANEL_MIN_WIDTH), max);
}

function applyCodePanelSize() {
    const root = document.documentElement;
    root.style.setProperty("--code-panel-width", shownCodePanelWidth() + "px");
    root.style.setProperty("--code-panel-max-width", codePanelMaxWidth() + "px");
    root.classList.toggle("code-panel-filled", codePanelFilled());
}

function setCodePanelWidth(width) {
    const max = codePanelMaxWidth();
    width = Math.round(Math.min(Math.max(width, CODE_PANEL_MIN_WIDTH), max));
    localStorage.setItem(CODE_PANEL_WIDTH_KEY, String(width));
    localStorage.setItem(CODE_PANEL_FILLED_KEY, "false");
    applyCodePanelSize();
}

// Across the whole canvas, or back to the width it had
function toggleCodePanelSize() {
    localStorage.setItem(CODE_PANEL_FILLED_KEY, codePanelFilled() ? "false" : "true");
    applyCodePanelSize();
}

document.addEventListener("pointerdown", event => {
    const handle = event.target.closest(".code-overlay-resizer");
    if (!handle || event.button !== 0) return;
    event.preventDefault();
    const overlay = handle.closest(".code-overlay");
    const right = overlay.getBoundingClientRect().right;
    overlay.classList.add("resizing");
    handle.setPointerCapture(event.pointerId);
    const move = moveEvent => setCodePanelWidth(right - moveEvent.clientX);
    const end = () => {
        overlay.classList.remove("resizing");
        handle.removeEventListener("pointermove", move);
        handle.removeEventListener("pointerup", end);
        handle.removeEventListener("pointercancel", end);
    };
    handle.addEventListener("pointermove", move);
    handle.addEventListener("pointerup", end);
    handle.addEventListener("pointercancel", end);
});

document.addEventListener("dblclick", event => {
    if (event.target.closest(".code-overlay-resizer")) toggleCodePanelSize();
});

document.addEventListener("keydown", event => {
    const handle = event.target.closest && event.target.closest(".code-overlay-resizer");
    if (!handle || !["ArrowLeft", "ArrowRight"].includes(event.key)) return;
    event.preventDefault();
    // the panel grows to the left
    setCodePanelWidth(shownCodePanelWidth() + (event.key === "ArrowLeft" ? CODE_PANEL_KEY_STEP : -CODE_PANEL_KEY_STEP));
});

window.addEventListener("resize", applyCodePanelSize);
applyCodePanelSize();


function setScriptPhase(stype) {
    // console.log("Setting editing type to", stype);
    fetch(scriptUIStateUrl, {
        method: "PATCH",
        headers: {
            "Content-Type": "application/json",
        },
        body: JSON.stringify({ editing_type: stype })
    })
    .then(res => res.json())
    .then(data => {
        if (data.html) {
            document.getElementById("canvas-wrapper").innerHTML = data.html;
            initializeCanvas(); // Reinitialize the canvas functionality
        }
    })
    .catch(error => console.error("Failed to update editing type", error));
}



function changeDeck(deck) {
    fetch(scriptUIStateUrl, {
        method: "PATCH",
        headers: {
            "Content-Type": "application/json",
        },
        body: JSON.stringify({ deck_name: deck })
    })
    .then(res => res.json())
    .then(data => {
        if (data.html) {
            document.getElementById("sidebar-wrapper").innerHTML = data.html;
            initializeToolbox();
        }
    })
    .catch(error => console.error("Failed to change deck", error));
}



function toggleAutoFill(button) {
    const on = button.getAttribute("aria-pressed") !== "true";
    button.setAttribute("aria-pressed", on ? "true" : "false");
    button.classList.toggle("active", on);
    fetch(scriptUIStateUrl, {
        method: "PATCH",
        headers: {
            "Content-Type": "application/json",
        },
        body: JSON.stringify({ autofill: on })
    })
    .then(res => res.json())
    .then(data => {
        // the open groups' forms are filled in, or not, from now on
        if (data.success) reloadToolboxActions();
    })
    .catch(error => console.error("Failed to change auto fill", error));
}
// Restore state on page load
document.addEventListener('DOMContentLoaded', () => {
    const savedState = localStorage.getItem('showLineNumbers');
    const checkbox = document.getElementById('toggleLineNumbers');

    if (savedState === 'true') {
        checkbox.checked = true;
    }
    if (checkbox) {
        toggleLineNumbers(false);  // don't overwrite localStorage on load
        checkbox.addEventListener('change', () => toggleLineNumbers());
    }

});