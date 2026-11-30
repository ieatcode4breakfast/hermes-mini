// Shared modal lifecycle for bottom-sheet dialogs (model picker and approvals picker):
// manages background inert state, one history entry per open (so Android Back closes the sheet
// instead of leaving the app), Tab focus trapping, initial focus placement, and focus return.

const FOCUSABLE_SELECTOR = "button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href], [tabindex]:not([tabindex='-1'])";

export function focusableIn(container) {
  if (!container) return [];
  return [...container.querySelectorAll(FOCUSABLE_SELECTOR)].filter((el) => !el.disabled && !el.hidden && !el.closest("[hidden]"));
}

export function createModalLifecycle({
  sheet,
  historyKey,
  onOpen,
  onClose,
  initialFocus = null,
  fallbackFocus = null,
  backgroundEl = null,
  isBlocked = null,
}) {
  let open = false;
  let prevFocus = null;
  let backPending = null;
  let resolveBack = null;

  const blocked = () => {
    if (typeof isBlocked === "function" && isBlocked()) return true;
    const confirmEl = typeof document !== "undefined" ? document.getElementById("confirmDialog") : null;
    return Boolean(confirmEl && confirmEl.classList.contains("open"));
  };

  const bg = () => backgroundEl || (typeof document !== "undefined" ? document.querySelector(".app") : null);

  function setSheetTabIndex() {
    if (sheet && !sheet.hasAttribute("tabindex")) sheet.setAttribute("tabindex", "-1");
  }

  function openModal() {
    if (open) return Promise.resolve(false);
    if (backPending) return backPending.then(() => openModal());
    setSheetTabIndex();
    open = true;
    prevFocus = typeof document !== "undefined" ? document.activeElement : null;
    const app = bg();
    if (app) app.inert = true;
    if (!(history.state && history.state[historyKey] === true)) {
      history.pushState({ [historyKey]: true }, "");
    }
    onOpen?.();
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => {
        if (!open) return;
        const target = (typeof initialFocus === "function" ? initialFocus() : initialFocus) || sheet;
        target?.focus?.({ preventScroll: true });
      });
    }
    return Promise.resolve(true);
  }

  function closeModal({ viaPop = false } = {}) {
    if (!open) return backPending || Promise.resolve();
    open = false;
    onClose?.({ viaPop });
    const app = bg();
    if (app) app.inert = false;
    const fallback = typeof fallbackFocus === "function" ? fallbackFocus() : fallbackFocus;
    const target = prevFocus && prevFocus.isConnected && typeof prevFocus.focus === "function" ? prevFocus : fallback;
    prevFocus = null;
    if (target && target.isConnected && typeof target.focus === "function") {
      target.focus({ preventScroll: true });
    }
    if (!viaPop && history.state && history.state[historyKey] === true) {
      backPending = new Promise((resolve) => {
        resolveBack = resolve;
      });
      history.back();
      return backPending;
    }
    return Promise.resolve();
  }

  function handleKeydown(event) {
    if (!open || blocked()) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      void closeModal();
      return;
    }
    if (event.key === "Tab") {
      const items = focusableIn(sheet);
      event.preventDefault();
      event.stopPropagation();
      if (!items.length) {
        sheet?.focus?.({ preventScroll: true });
        return;
      }
      const index = items.indexOf(document.activeElement);
      const next = event.shiftKey
        ? (index <= 0 ? items.length - 1 : index - 1)
        : (index === -1 || index === items.length - 1 ? 0 : index + 1);
      items[next].focus({ preventScroll: true });
    }
  }

  function handlePopstate(event) {
    if (resolveBack) {
      const resolve = resolveBack;
      resolveBack = null;
      backPending = null;
      resolve();
      event.stopImmediatePropagation?.();
      return;
    }
    if (open && !(event.state && event.state[historyKey] === true) && !blocked()) {
      void closeModal({ viaPop: true });
      event.stopImmediatePropagation?.();
    }
  }

  document.addEventListener("keydown", handleKeydown);
  window.addEventListener("popstate", handlePopstate);

  return {
    open: openModal,
    close: closeModal,
    isOpen: () => open,
    destroy() {
      document.removeEventListener("keydown", handleKeydown);
      window.removeEventListener("popstate", handlePopstate);
    },
  };
}
