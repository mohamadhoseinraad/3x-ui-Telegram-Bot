(() => {
  const app = document.querySelector("#mini-app");
  const webApp = window.Telegram?.WebApp;
  const content = app.querySelector("#mini-content");
  const status = app.querySelector("#mini-status");
  const retry = app.querySelector("#mini-retry");
  const openBot = app.querySelector("#mini-open-bot");
  const copyStatus = app.querySelector("#mini-copy-status");
  const language = app.querySelector(".mini-language");

  language.hash = window.location.hash;

  async function loadFragment(url) {
    const response = await fetch(url, {
      method: "POST",
      credentials: "omit",
      cache: "no-store",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({init_data: webApp.initData}),
    });
    if (!response.ok) {
      const message = {
        401: app.dataset.expired,
        404: app.dataset.serviceMissing,
      }[response.status];
      return {error: message || app.dataset.error, expired: response.status === 401};
    }
    return {html: await response.text()};
  }

  async function loadDashboard() {
    retry.hidden = true;
    openBot.hidden = true;
    status.hidden = false;
    status.textContent = app.dataset.loading;

    try {
      const result = await loadFragment(app.dataset.dashboardUrl);
      if (result.error) {
        status.textContent = result.error;
        retry.hidden = result.expired;
        openBot.hidden = !result.expired;
        return;
      }
      content.innerHTML = result.html;
      status.hidden = true;
    } catch {
      status.textContent = app.dataset.error;
      retry.hidden = false;
    }
  }

  async function loadService(details) {
    const panel = details.querySelector(".mini-service-content");
    if (panel.getAttribute("aria-busy") === "true") return;
    panel.setAttribute("aria-busy", "true");
    panel.textContent = app.dataset.loading;

    try {
      const result = await loadFragment(details.dataset.serviceUrl);
      if (result.error) {
        panel.textContent = result.error;
      } else {
        panel.innerHTML = result.html;
      }
    } catch {
      panel.textContent = app.dataset.error;
    } finally {
      panel.removeAttribute("aria-busy");
    }
  }

  app.addEventListener("toggle", (event) => {
    const details = event.target;
    if (details.open && details.dataset.serviceUrl) void loadService(details);
  }, true);

  app.addEventListener("click", async (event) => {
    const link = event.target.closest("a");
    const target = link?.getAttribute("href");
    if (target?.startsWith("#mini-")) {
      event.preventDefault();
      document.getElementById(target.slice(1))?.scrollIntoView();
      return;
    }
    if (link?.hostname === "t.me" && webApp?.initData && webApp.openTelegramLink) {
      event.preventDefault();
      webApp.openTelegramLink(link.href);
      return;
    }

    const button = event.target.closest("[data-copy]");
    if (!button) return;
    const input = button.closest(".mini-copy").querySelector("input");
    copyStatus.textContent = "";
    try {
      await navigator.clipboard.writeText(input.value);
      copyStatus.textContent = app.dataset.copied;
    } catch {
      input.focus();
      input.select();
      input.setSelectionRange(0, input.value.length);
      copyStatus.textContent = app.dataset.copyFailed;
    }
  });

  if (webApp?.initData) {
    document.documentElement.dataset.telegramTheme = webApp.colorScheme;
    webApp.onEvent("themeChanged", () => {
      document.documentElement.dataset.telegramTheme = webApp.colorScheme;
    });
    webApp.ready();
    webApp.expand();
    retry.addEventListener("click", loadDashboard);
    void loadDashboard();
  } else {
    webApp?.ready();
    status.textContent = app.dataset.openInTelegram;
    openBot.hidden = false;
  }
})();
