(function () {
  "use strict";

  // Dismiss flash messages.
  document.addEventListener("click", function (event) {
    var dismiss = event.target.closest("[data-dismiss]");
    if (!dismiss) return;
    var flash = dismiss.closest(".flash");
    if (flash) flash.remove();
  });

  // Ask before submitting anything with data-confirm.
  document.addEventListener(
    "submit",
    function (event) {
      var form = event.target;
      if (!(form instanceof HTMLFormElement)) return;
      var message = form.getAttribute("data-confirm");
      if (message && !window.confirm(message)) {
        event.preventDefault();
      }
    },
    true
  );

  // Live theme preview + custom currency handling (setup and settings).
  document.addEventListener("change", function (event) {
    var target = event.target;
    if (target.matches && target.matches('input[name="theme"][type="radio"]')) {
      document.documentElement.setAttribute("data-theme", target.value);
    }
    if (target.matches && target.matches('input[name="font"][type="radio"]')) {
      document.documentElement.setAttribute("data-font", target.value);
    }
    if (target.matches && target.matches('input[name="currency_preset"]')) {
      var picker = target.closest("[data-currency-picker]");
      var custom = picker && picker.querySelector("[data-currency-custom]");
      if (custom) {
        if (target.value === "") {
          custom.focus();
        } else {
          custom.value = "";
        }
      }
    }
  });
  document.addEventListener("input", function (event) {
    var target = event.target;
    if (target.matches && target.matches("[data-currency-custom]")) {
      var picker = target.closest("[data-currency-picker]");
      var radio = picker && picker.querySelector("[data-currency-custom-radio]");
      if (radio && target.value.trim() !== "") radio.checked = true;
    }
  });

  // Collapse/expand long ledger tables to 10 rows at a time.
  document.addEventListener("click", function (event) {
    var toggle = event.target.closest("[data-collapse-toggle]");
    if (!toggle) return;
    var table = document.getElementById(toggle.getAttribute("data-collapse-toggle"));
    if (!table) return;
    var collapsed = table.classList.toggle("is-collapsed");
    toggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
    toggle.textContent = collapsed
      ? toggle.getAttribute("data-collapsed-label")
      : toggle.getAttribute("data-expanded-label");
  });

  // Preserve the current scroll position across same-page form submissions
  // (filters, tax settings, update check, backups, etc.). The server redirect
  // reloads the page; base.html restores this value before first paint.
  var SCROLL_KEY = "numden:scroll-preserve";
  document.addEventListener("submit", function (event) {
    if (event.defaultPrevented) return;
    try {
      sessionStorage.setItem(
        SCROLL_KEY,
        JSON.stringify({
          path: window.location.pathname,
          y: window.scrollY || document.documentElement.scrollTop || 0,
          at: Date.now()
        })
      );
    } catch (e) {
      // sessionStorage may be unavailable; ignore and use normal navigation.
    }
  });

  // Submit filter/setting forms when a select with data-auto-submit changes.
  document.addEventListener("change", function (event) {
    var field = event.target.closest("[data-auto-submit]");
    if (!field || !field.form) return;
    if (typeof field.form.requestSubmit === "function") {
      field.form.requestSubmit();
    } else {
      field.form.submit();
    }
  });

  // Order status + refund helper (edit-order page).
  var statusSelect = document.querySelector("[data-order-status]");
  var refundInputEarly = document.querySelector("[data-refund-input]");
  function syncOrderStatus() {
    if (!statusSelect || !refundInputEarly) return;
    var totalField = document.querySelector('[data-calc="total"]');
    var status = statusSelect.value;
    if (status === "refunded") {
      refundInputEarly.value = totalField ? totalField.value : refundInputEarly.value;
      refundInputEarly.readOnly = true;
    } else if (status === "part_refunded") {
      refundInputEarly.readOnly = false;
    } else {
      refundInputEarly.value = "0.00";
      refundInputEarly.readOnly = true;
    }
    var refundRow = document.querySelector("[data-refund-row]");
    if (refundRow) {
      refundRow.classList.toggle("is-muted", status === "paid" || status === "cancelled");
    }
  }
  if (statusSelect) {
    statusSelect.addEventListener("change", function () {
      syncOrderStatus();
      if (refundInputEarly) {
        refundInputEarly.dispatchEvent(new Event("input", { bubbles: true }));
      }
    });
    var totalEarly = document.querySelector('[data-calc="total"]');
    if (totalEarly) {
      totalEarly.addEventListener("input", function () {
        if (statusSelect.value === "refunded") syncOrderStatus();
      });
    }
  }

  // Show the relevant market/custom tax fields on setup and settings.
  function syncTaxProfileFields() {
    var select = document.querySelector("[data-tax-profile-select]");
    if (!select) return;
    var value = select.value;
    document.querySelectorAll("[data-tax-profile-group]").forEach(function (group) {
      var groupName = group.getAttribute("data-tax-profile-group");
      var show = false;
      if (groupName === value) show = true;
      if (groupName === "none" && value !== "uk" && value !== "custom") show = true;
      group.hidden = !show;
    });
  }
  document.addEventListener("change", function (event) {
    if (
      event.target.matches &&
      event.target.matches("[data-tax-profile-select]")
    ) {
      syncTaxProfileFields();
    }
  });
  syncTaxProfileFields();

  // Daily GitHub release check + in-app update dialog.
  (function () {
    var dialog = document.getElementById("update-dialog");
    if (!dialog) return;
    var csrfMeta = document.querySelector('meta[name="csrf-token"]');
    var csrf = csrfMeta ? csrfMeta.getAttribute("content") : "";
    var installBtn = document.getElementById("update-install-btn");
    var laterBtn = document.getElementById("update-later-btn");
    var releaseLink = document.getElementById("update-release-link");
    var statusEl = document.getElementById("update-status");
    var notesEl = document.getElementById("update-notes");
    var updateInfo = null;
    var pollAttempts = 0;

    function openDialog() {
      if (typeof dialog.showModal === "function") {
        if (!dialog.open) dialog.showModal();
      } else {
        dialog.setAttribute("open", "");
      }
    }
    function closeDialog() {
      if (typeof dialog.close === "function") {
        dialog.close();
      } else {
        dialog.removeAttribute("open");
      }
    }
    function populate(data) {
      var currentEl = document.getElementById("update-current-version");
      var latestEl = document.getElementById("update-latest-version");
      if (currentEl) currentEl.textContent = data.current_version || "";
      if (latestEl) latestEl.textContent = data.latest_version || "";
      if (releaseLink) {
        releaseLink.href = data.html_url || "https://github.com/edd90k/numden/releases";
      }
      if (notesEl) {
        if (data.body) {
          notesEl.textContent = data.body;
          notesEl.hidden = false;
        } else {
          notesEl.textContent = "";
          notesEl.hidden = true;
        }
      }
      if (installBtn) {
        installBtn.disabled = !data.asset_url;
        if (!data.asset_url) {
          installBtn.title = "No Flatpak asset was found on this release.";
        } else {
          installBtn.title = "";
        }
      }
      if (statusEl) statusEl.textContent = "";
    }
    function shouldShow(data) {
      return Boolean(
        data &&
        data.available &&
        data.latest_version &&
        data.dismissed_version !== data.latest_version
      );
    }
    function checkForUpdate() {
      fetch("/api/update", {
        headers: { Accept: "application/json" },
        cache: "no-store",
      })
        .then(function (response) {
          return response.json();
        })
        .then(function (data) {
          updateInfo = data;
          populate(data);
          if (shouldShow(data)) {
            openDialog();
            return;
          }
          if (!data.last_checked && data.checking && pollAttempts < 6) {
            pollAttempts += 1;
            window.setTimeout(checkForUpdate, 1500);
          }
        })
        .catch(function () {});
    }

    if (installBtn) {
      installBtn.addEventListener("click", function () {
        if (!updateInfo || !updateInfo.asset_url) return;
        installBtn.disabled = true;
        laterBtn.disabled = true;
        if (statusEl) {
          statusEl.textContent = "Downloading, verifying and installing the update…";
        }
        fetch("/api/update/install", {
          method: "POST",
          headers: {
            "X-CSRF-Token": csrf,
            Accept: "application/json",
          },
        })
          .then(function (response) {
            return response.json().then(function (data) {
              return { ok: response.ok, data: data };
            });
          })
          .then(function (result) {
            var payload = result.data || {};
            if (!result.ok || !payload.ok) {
              if (statusEl) {
                statusEl.textContent =
                  payload.error || "Could not install the update.";
              }
              installBtn.disabled = false;
              laterBtn.disabled = false;
              return;
            }
            if (statusEl) statusEl.textContent = payload.message || "Update ready.";
            if (payload.installed) {
              installBtn.textContent = "Installed";
              installBtn.disabled = true;
              laterBtn.textContent = "Close";
            } else {
              installBtn.disabled = false;
            }
            laterBtn.disabled = false;
          })
          .catch(function () {
            if (statusEl) {
              statusEl.textContent = "Could not contact the local update service.";
            }
            installBtn.disabled = false;
            laterBtn.disabled = false;
          });
      });
    }
    if (laterBtn) {
      laterBtn.addEventListener("click", function () {
        if (updateInfo && updateInfo.latest_version) {
          fetch("/api/update/dismiss", {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-CSRF-Token": csrf,
            },
            body: JSON.stringify({ version: updateInfo.latest_version }),
          }).catch(function () {});
        }
        closeDialog();
      });
    }
    dialog.addEventListener("cancel", function (event) {
      event.preventDefault();
      if (laterBtn) laterBtn.click();
    });
    checkForUpdate();
  })();

  // Live order calculator on the order form.
  var card = document.querySelector("[data-order-calc]");
  if (!card) return;

  var currency = card.getAttribute("data-currency") || "£";
  var inputs = {
    total: document.querySelector('[data-calc="total"]'),
    shipping: document.querySelector('[data-calc="shipping"]'),
    fees: document.querySelector('[data-calc="fees"]'),
    refund: document.querySelector('[data-calc="refund"]'),
  };
  var outputs = {
    total: card.querySelector('[data-calc-out="total"]'),
    shipping: card.querySelector('[data-calc-out="shipping"]'),
    fees: card.querySelector('[data-calc-out="fees"]'),
    refund: card.querySelector('[data-calc-out="refund"]'),
    left: card.querySelector('[data-calc-out="left"]'),
  };

  function parseMoney(raw) {
    var text = String(raw || "")
      .trim()
      .replace(/[\s\u00a0]/g, "")
      .replace("−", "-");
    var negative = false;
    if (text.charAt(0) === "-") {
      negative = true;
      text = text.slice(1);
    } else if (text.charAt(0) === "+") {
      text = text.slice(1);
    }
    text = text.replace(/[^0-9.,]/g, "");
    if (!text) return 0;

    if (text.indexOf(",") !== -1 && text.indexOf(".") !== -1) {
      if (text.lastIndexOf(",") > text.lastIndexOf(".")) {
        text = text.replace(/\./g, "").replace(",", ".");
      } else {
        text = text.replace(/,/g, "");
      }
    } else if (text.indexOf(",") !== -1) {
      var parts = text.split(",");
      if (parts.length === 2 && parts[1].length >= 1 && parts[1].length <= 2) {
        text = parts[0] + "." + parts[1];
      } else if (
        parts.slice(1).every(function (part) {
          return /^\d{3}$/.test(part);
        })
      ) {
        text = parts.join("");
      } else {
        return NaN;
      }
    }
    if ((text.match(/\./g) || []).length > 1) return NaN;
    var value = Number(text);
    if (!Number.isFinite(value)) return NaN;
    return negative ? -value : value;
  }

  function formatMoney(value) {
    var negative = value < 0;
    var absolute = Math.abs(value).toLocaleString("en-GB", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    });
    return (negative ? "-" : "") + currency + absolute;
  }

  function setOutput(element, text) {
    if (element) element.textContent = text;
  }

  function update() {
    var total = parseMoney(inputs.total ? inputs.total.value : "");
    var shipping = parseMoney(inputs.shipping ? inputs.shipping.value : "");
    var fees = parseMoney(inputs.fees ? inputs.fees.value : "");
    var hasRefund = Boolean(inputs.refund);
    var refund = hasRefund ? parseMoney(inputs.refund.value) : 0;

    if ([total, shipping, fees, refund].some(Number.isNaN)) {
      setOutput(outputs.total, "—");
      setOutput(outputs.shipping, "—");
      setOutput(outputs.fees, "—");
      setOutput(outputs.refund, "—");
      setOutput(outputs.left, "—");
      if (outputs.left) outputs.left.classList.remove("neg");
      return;
    }

    setOutput(outputs.total, formatMoney(total));
    setOutput(outputs.shipping, "-" + formatMoney(Math.abs(shipping)));
    setOutput(outputs.fees, "-" + formatMoney(Math.abs(fees)));
    setOutput(outputs.refund, "-" + formatMoney(Math.abs(refund)));

    var status = statusSelect ? statusSelect.value : "paid";
    var netTotal = status === "cancelled" ? 0 : Math.max(0, total - refund);
    var left = netTotal - shipping - fees;
    setOutput(outputs.left, formatMoney(left));
    if (outputs.left) outputs.left.classList.toggle("neg", left < 0);
  }

  Object.keys(inputs).forEach(function (key) {
    if (inputs[key]) inputs[key].addEventListener("input", update);
  });
  if (statusSelect) syncOrderStatus();
  update();
})();
