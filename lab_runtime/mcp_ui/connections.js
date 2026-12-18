const connectionCopy = {
  title: ["Lab connections", "Սարքերի կապը"],
  hardware: ["Hardware", "Իրական սարքեր"],
  simulation: ["Simulation", "Մոդելավորում"],
  checked: ["Checked", "Ստուգվել է"],
  check: ["Refresh", "Թարմացնել"],
  checking: ["Checking connections…", "Կապը ստուգվում է…"],
  find: ["Find devices", "Գտնել սարքերը"],
  finding: ["Looking for devices…", "Սարքերը որոնվում են…"],
  inventory: ["Devices on this computer", "Այս համակարգչի սարքերը"],
  discoverFailed: ["Device search failed. Check the local service and try again.", "Որոնումը ձախողվեց։ Ստուգիր տեղական ծառայությունը և կրկին փորձիր։"],
  offline: ["Lab service unreachable. Start the service on the lab computer, then refresh.", "Լաբի ծառայությունն անհասանելի է։ Գործարկիր այն լաբի համակարգչում և թարմացրու։"],
  stale: ["Last known status. Refresh to check the current connections.", "Վերջին հայտնի վիճակն է։ Ընթացիկ կապերը ստուգելու համար թարմացրու։"],
  signIn: ["Sign in for motion", "Մուտք գործել՝ տպիչը շարժելու համար"],
  signInPending: ["Finish signing in at the printer console, then refresh.", "Ավարտիր մուտքը տպիչի պատուհանում և թարմացրու։"],
  signInFailed: ["Sign-in could not open. Check the connection guide.", "Մուտքի պատուհանը չբացվեց։ Ստուգիր միացման ուղեցույցը։"],
  capture: ["Take two photos", "Նկարել երկու տեսախցիկով"],
  capturing: ["Taking photos…", "Լուսանկարվում է…"],
  captured: ["Captured", "Նկարվել է"],
  captureFailed: ["No camera pair returned. Refresh and check the camera setup.", "Նկարները չստացվեցին։ Թարմացրու և ստուգիր տեսախցիկների կարգավորումները։"],
  setup: ["Connection guide", "Միացման ուղեցույց"],
  close: ["Close", "Փակել"],
  other: ["Other camera", "Այլ տեսախցիկ"],
  candidate: ["Unassigned", "Նշված չէ"],
  ports: ["Serial ports", "Հաջորդական պորտեր"],
  cameras: ["Cameras", "Տեսախցիկներ"],
  spectrometers: ["Spectrometers", "Սպեկտրաչափեր"],
  noMatches: ["None detected", "Չի հայտնաբերվել"],
  failed: ["Check unavailable", "Ստուգումն անհասանելի է"],
  copy: ["Copy", "Պատճենել"],
  copied: ["Copied", "Պատճենված է"],
  selected: ["Selected for copying", "Ընտրված է պատճենելու համար"],
  help: ["Select an instrument for setup steps", "Ընտրիր սարքը՝ միացման քայլերը տեսնելու համար"],
};

const connectionIcons = {
  printer: "M3 20V4h18v16M2 20h20M3 8h18M8 4v4m7-4v4M10 8v4l2 2 2-2V8M7 17h10",
  pump: "M4 3h10v4H4zM6 7v9h6V7M9 16v5M6 11h3M18 9s-3 4-3 6a3 3 0 0 0 6 0c0-2-3-6-3-6Z",
  cameras: "M3 6h18a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1ZM10 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0Zm10 0a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z",
  raman: "M2 18h4l2-7 3 7 3-14 3 14 2-5 1 5h2",
  refresh: "M20 10a8.2 8.2 0 1 0-1.8 7.6M20 4v6h-6",
  find: "M10.5 18a7.5 7.5 0 1 0 0-15 7.5 7.5 0 0 0 0 15ZM16 16l5 5",
  arrow: "m7 10 5 5 5-5",
  close: "m6 6 12 12M18 6 6 18",
};

function connectionIcon(key) {
  const namespace = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(namespace, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.classList.add("conn-icon");
  const path = document.createElementNS(namespace, "path");
  path.setAttribute("d", connectionIcons[key]);
  svg.append(path);
  return svg;
}

function connectionElement(tag, text, style) {
  const item = document.createElement(tag);
  if (text != null) item.textContent = text;
  if (style) item.className = style;
  return item;
}

function createConnectionView(root, actions) {
  const el = connectionElement;
  let report, language, offline, selected, inventory, operation, error, staleTimer, images, signInPending;
  const t = key => connectionCopy[key][language === "hy" ? 1 : 0];
  const clock = seconds => new Date(seconds * 1000).toLocaleTimeString(language === "hy" ? "hy-AM" : "en-GB",
    {hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false});
  root.classList.add("connection-view");

  function button(action, label, onClick, icon) {
    const control = el("button", null, "conn-action");
    control.type = "button";
    control.dataset.action = action;
    if (icon) control.append(connectionIcon(icon));
    control.append(document.createTextNode(label));
    control.addEventListener("click", onClick);
    return control;
  }

  async function request(action) {
    if (operation) return;
    operation = action;
    if (action === "capture") images = null;
    error = "";
    const requestedLanguage = language;
    render();
    try {
      const result = await actions[action](language);
      if (requestedLanguage !== language) return;
      if (action === "discover") {
        if (!report || result.mode !== report.mode) return;
        inventory = result;
        selected = "inventory";
      } else if (action === "capture") {
        if (report && result.mode === report.mode) images = result;
      } else if (action === "signIn") {
        signInPending = true;
      } else if (result) {
        update(result, result.language);
      }
    } catch {
      if (action === "discover") error = "discoverFailed";
      else if (action === "capture" || action === "signIn") error = action + "Failed";
      else update(null, language, true);
    } finally {
      operation = "";
      render();
    }
  }

  function deviceButton(item) {
    const control = button(item.id, "", () => {
      selected = selected === item.id ? "" : item.id;
      render();
    });
    control.className = "device conn-device";
    control.dataset.state = item.state;
    control.setAttribute("aria-expanded", String(selected === item.id));
    control.setAttribute("aria-controls", "connection-detail");
    const name = el("span", null, "conn-name");
    name.append(connectionIcon(item.id), el("strong", item.name), connectionIcon("arrow"));
    control.append(name, el("span", item.label, "conn-status"), el("span", item.summary, "conn-summary"));
    return control;
  }

  function guide(item) {
    const content = el("div", null, "conn-guide");
    const facts = el("dl", null, "conn-facts");
    for (const [name, value] of Object.entries(item.facts)) {
      facts.append(el("dt", name), el("dd", value));
    }
    if (facts.childElementCount) content.append(facts);
    const instructions = el("div");
    const list = el("ol");
    for (const text of item.steps) list.append(el("li", text));
    instructions.append(list);
    if (item.can_sign_in && !report.reservation) {
      const login = button("sign-in", t("signIn"), () => request("signIn"));
      login.disabled = Boolean(operation) || Boolean(signInPending);
      instructions.append(login);
      if (signInPending) instructions.append(el("p", t("signInPending"), "conn-note"));
    }
    if (item.can_capture && !report.reservation) {
      const take = button("capture", t(operation === "capture" ? "capturing" : "capture"),
        () => request("capture"), "cameras");
      take.disabled = Boolean(operation);
      instructions.append(take);
    }
    content.append(instructions);
    return content;
  }

  async function copyValue(control, code) {
    let message = "copied";
    try {
      await navigator.clipboard.writeText(code.textContent);
    } catch {
      const range = document.createRange();
      range.selectNodeContents(code);
      window.getSelection().removeAllRanges();
      window.getSelection().addRange(range);
      message = "selected";
    }
    control.textContent = t(message);
    setTimeout(() => { control.textContent = t("copy"); }, 2000);
  }

  function deviceList() {
    const content = el("div", null, "conn-inventory");
    const groups = [
      ["ports", inventory.serial_ports, "port", ["port_scan_failed"]],
      ["cameras", inventory.cameras, "id", ["camera_scan_failed"]],
      ["spectrometers", inventory.spectrometers, "serial", ["avaspec_error", "avaspec_windows", "raman_busy"]],
    ];
    for (const [group, devices, key, failures] of groups) {
      const section = el("section");
      section.append(el("h4", t(group)));
      if (!devices.length) {
        const failed = failures.some(code => inventory.issues.includes(code));
        section.append(el("p", t(failed ? "failed" : "noMatches"), "conn-note"));
      }
      for (const [index, item] of devices.entries()) {
        const row = el("div", null, "conn-entry");
        const identity = el("div");
        const code = el("code", item[key]);
        let assignment = item.status?.replaceAll("_", " ");
        if (group === "ports") assignment = item.assigned ? "LAB_PUMP_PORT" : t("candidate");
        if (group === "cameras") {
          assignment = item.assigned.map(n => "LAB_CAMERA_" + n).join(", ") || t("candidate");
          if (!item.supported) assignment = t("other");
        }
        identity.append(el("strong", item.name || item[key]), el("span", assignment, "conn-note"), code);
        const copy = button("copy-" + group + index, t("copy"), event => copyValue(event.currentTarget, code));
        copy.setAttribute("aria-label", t("copy") + " " + item[key]);
        row.append(identity, copy);
        section.append(row);
      }
      content.append(section);
    }
    for (const message of inventory.messages) content.append(el("p", message, "conn-note"));
    return content;
  }

  function render() {
    const focus = root.contains(document.activeElement) ? document.activeElement.dataset.action : null;
    const header = el("div", null, "conn-head");
    const heading = el("div", null, "conn-heading");
    const title = el("h2", t("title"));
    title.id = "connection-title";
    heading.append(title);
    if (report) {
      heading.append(el("span", t(report.mode), "conn-mode"));
      heading.append(el("span", t("checked") + " " + clock(report.checked_at), "conn-note"));
    }
    header.append(heading);
    const tools = el("div", null, "conn-tools");
    if (report?.mode === "hardware" && actions.discover) {
      const scan = button("find", operation === "discover" ? t("finding") : t("find"),
        () => request("discover"), "find");
      scan.disabled = Boolean(operation);
      scan.setAttribute("aria-controls", "connection-detail");
      tools.append(scan);
    }
    if (actions.refresh && (report || offline)) {
      const check = button("refresh", operation === "refresh" ? t("checking") : t("check"),
        () => request("refresh"), "refresh");
      check.disabled = Boolean(operation);
      tools.append(check);
    }
    header.append(tools);
    const body = [header];
    if (report) {
      const age = Date.now() - report.checked_at * 1000;
      if (age >= 60000 || error) body.push(el("p", t(error || "stale"), "conn-alert"));
      const grid = el("div", null, "conn-grid");
      grid.append(...report.devices.map(deviceButton));
      body.push(grid);
      const item = report.devices.find(device => device.id === selected);
      const listing = selected === "inventory" && inventory;
      const detail = el("section", null, "conn-detail");
      detail.id = "connection-detail";
      detail.hidden = !listing && !item;
      if (listing || item) {
        const bar = el("div", null, "conn-head");
        const label = listing ? t("inventory") + " · " + clock(inventory.scanned_at) : item.name + " · " + t("setup");
        const close = button("close", "", () => {
          selected = "";
          render();
          root.querySelector('[data-action="' + (listing ? "find" : item.id) + '"]')?.focus();
        }, "close");
        close.setAttribute("aria-label", t("close"));
        bar.append(el("h3", label), close);
        detail.append(bar, listing ? deviceList() : guide(item));
        if (item?.id === "cameras" && images) {
          const pair = el("div", null, "conn-photos");
          for (const [index, source] of images.photos.entries()) {
            const figure = el("figure");
            const photo = el("img");
            photo.alt = t("cameras") + " · " + (index + 1);
            photo.src = source;
            figure.append(photo, el("figcaption", "#" + (index + 1) + " · " + t("captured")
              + " " + clock(images.times[index]), "conn-note"));
            pair.append(figure);
          }
          detail.append(pair);
        }
      }
      body.push(detail);
      const footer = el("div", null, "conn-foot");
      if (report.reservation) {
        footer.append(el("span", report.reservation.message));
      } else if (!item && !listing) {
        footer.append(el("span", t("help"), "conn-note"));
      }
      if (footer.childElementCount) body.push(footer);
    } else {
      body.push(el("p", t(offline ? "offline" : "checking"), offline ? "conn-alert" : "conn-note"));
    }
    root.replaceChildren(...body);
    if (focus) root.querySelector('[data-action="' + focus + '"]')?.focus({preventScroll: true});
  }

  function update(next, lang = "en", unavailable = false) {
    if (report === next && lang === language && offline === unavailable && root.querySelector(".conn-head")) return;
    if (next?.mode !== report?.mode || lang !== language) {
      inventory = null;
      selected = next?.focus || "";
    }
    images = null;
    signInPending = false;
    report = next;
    language = lang;
    offline = unavailable;
    error = "";
    clearTimeout(staleTimer);
    if (report) {
      const delay = report.checked_at * 1000 + 60000 - Date.now();
      if (delay > 0) staleTimer = setTimeout(render, delay + 50);
    }
    render();
  }

  return {update};
}
