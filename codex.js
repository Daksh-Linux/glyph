/* Glyph's Codex connector and hosted-chat preparation. No credentials are saved here. */
(function () {
  "use strict";

  var dialog, shell, connectorPanel, chatPanel, feedback, connectorTab, chatTab;
  var status = null, selectedTab = "connect", opener = null, requestController = null;
  var conversation = [], threadId = null, draft = "", includeContext = false, busy = false;
  var tokenNode = null, loadingStatus = false;

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function append(parent) {
    Array.prototype.slice.call(arguments, 1).forEach(function (child) {
      if (child) parent.appendChild(child);
    });
    return parent;
  }
  function button(label, className, action) {
    var node = el("button", className || "gcodex-btn", label);
    node.type = "button";
    if (action) node.addEventListener("click", action);
    return node;
  }
  function announce(message, error) {
    if (!feedback) return;
    feedback.textContent = message || "";
    feedback.dataset.error = error ? "true" : "false";
  }
  function context() {
    try {
      if (typeof window.glyphCodexContext === "function") return window.glyphCodexContext() || null;
      if (typeof activeId !== "undefined" && activeId && typeof active !== "undefined" && active) {
        return {id: activeId, title: active.title || "Current note"};
      }
    } catch (_) { /* The app can open the panel before its note state is ready. */ }
    return null;
  }
  function safeError(data, fallback) {
    return data && typeof data.error_description === "string" ? data.error_description :
      data && typeof data.message === "string" ? data.message :
      data && typeof data.error === "string" ? data.error : fallback;
  }
  async function api(path, body, signal) {
    var response = await fetch(path, {
      method: body ? "POST" : "GET", credentials: "same-origin", cache: "no-store",
      headers: body ? {"Content-Type": "application/json"} : {},
      body: body ? JSON.stringify(Object.assign({}, body, {csrf: status && status.csrf})) : undefined,
      signal: signal
    });
    var data = await response.json().catch(function () { return {}; });
    if (!response.ok) throw new Error(safeError(data, "Glyph could not complete that request. Please try again."));
    return data;
  }
  async function copy(value, source) {
    try {
      if (!navigator.clipboard || !navigator.clipboard.writeText) throw new Error("unavailable");
      await navigator.clipboard.writeText(value);
      announce(source + " copied.");
    } catch (_) {
      announce("Copy is unavailable in this browser. Select the text and copy it manually.", true);
    }
  }
  function copyRow(value, label) {
    var row = el("div", "gcodex-url-row");
    var copyButton = button("Copy", "gcodex-btn gcodex-btn-copy", function () { copy(value, label); });
    copyButton.setAttribute("aria-label", "Copy " + label.toLowerCase());
    return append(row, el("code", "gcodex-code", value), copyButton);
  }
  function command(value, label) {
    var row = copyRow(value, label);
    row.className = "gcodex-command";
    return row;
  }
  function setTab(name, focus) {
    selectedTab = name;
    var connect = name === "connect";
    connectorPanel.hidden = !connect;
    chatPanel.hidden = connect;
    connectorTab.setAttribute("aria-selected", String(connect));
    chatTab.setAttribute("aria-selected", String(!connect));
    connectorTab.tabIndex = connect ? 0 : -1;
    chatTab.tabIndex = connect ? -1 : 0;
    if (focus) (connect ? connectorTab : chatTab).focus();
    if (!connect && status) renderChat();
    announce("");
  }
  function createPanel() {
    dialog = el("dialog", "gcodex-dialog");
    dialog.setAttribute("aria-labelledby", "gcodex-title");
    dialog.setAttribute("aria-describedby", "gcodex-subtitle");
    shell = el("div", "gcodex-shell");
    var header = el("header", "gcodex-header");
    var mark = el("div", "gcodex-mark", "✧");
    mark.setAttribute("aria-hidden", "true");
    var titleGroup = el("div", "gcodex-title-group");
    var title = el("h2", "gcodex-title", "Codex + Glyph");
    title.id = "gcodex-title";
    var subtitle = el("p", "gcodex-subtitle", "Your ideas, with a little more momentum.");
    subtitle.id = "gcodex-subtitle";
    var close = button("×", "gcodex-close", function () { dialog.close(); });
    close.setAttribute("aria-label", "Close Codex panel");
    append(header, mark, append(titleGroup, title, subtitle), close);
    var tabs = el("div", "gcodex-tabs");
    tabs.setAttribute("role", "tablist");
    tabs.setAttribute("aria-label", "Codex integration");
    connectorTab = button("Connect Codex", "gcodex-tab", function () { setTab("connect"); });
    chatTab = button("Chat in Glyph", "gcodex-tab", function () { setTab("chat"); });
    [[connectorTab, "gcodex-connect-tab", "gcodex-connect"], [chatTab, "gcodex-chat-tab", "gcodex-chat"]].forEach(function (entry) {
      entry[0].id = entry[1];
      entry[0].setAttribute("role", "tab");
      entry[0].setAttribute("aria-controls", entry[2]);
      entry[0].addEventListener("keydown", function (event) {
        if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
          event.preventDefault(); setTab(selectedTab === "connect" ? "chat" : "connect", true);
        } else if (event.key === "Home" || event.key === "End") {
          event.preventDefault(); setTab(event.key === "Home" ? "connect" : "chat", true);
        }
      });
    });
    append(tabs, connectorTab, chatTab);
    connectorPanel = el("section", "gcodex-panel");
    connectorPanel.id = "gcodex-connect";
    connectorPanel.setAttribute("role", "tabpanel");
    connectorPanel.setAttribute("aria-labelledby", "gcodex-connect-tab");
    chatPanel = el("section", "gcodex-panel gcodex-panel-chat");
    chatPanel.id = "gcodex-chat";
    chatPanel.setAttribute("role", "tabpanel");
    chatPanel.setAttribute("aria-labelledby", "gcodex-chat-tab");
    feedback = el("p", "gcodex-feedback");
    feedback.setAttribute("role", "status");
    feedback.setAttribute("aria-live", "polite");
    feedback.setAttribute("aria-atomic", "true");
    append(shell, header, tabs, connectorPanel, chatPanel, feedback);
    append(dialog, shell);
    document.body.appendChild(dialog);
    dialog.addEventListener("click", function (event) { if (event.target === dialog) dialog.close(); });
    // Keep Glyph's editor shortcuts from acting on notes while this modal owns focus.
    dialog.addEventListener("keydown", function (event) { event.stopPropagation(); });
    dialog.addEventListener("close", function () {
      if (requestController) requestController.abort();
      if (tokenNode) { tokenNode.remove(); tokenNode = null; }
      var candidates = [opener, document.getElementById("codexQuick"), document.getElementById("menuBtn")];
      for (var index = 0; index < candidates.length; index++) {
        var candidate = candidates[index];
        if (!candidate || !candidate.isConnected || typeof candidate.focus !== "function") continue;
        var rect = candidate.getBoundingClientRect();
        if (rect.width && rect.height && rect.right > 0 && rect.bottom > 0 && rect.left < window.innerWidth && rect.top < window.innerHeight) { candidate.focus(); break; }
      }
    });
    setTab(selectedTab);
  }
  function loading(panel) {
    panel.replaceChildren();
    append(panel, append(el("div", "gcodex-loading"), el("span", "gcodex-loading-dot"), el("span", "Connecting to your Glyph account…")));
  }
  async function refreshStatus() {
    if (loadingStatus) return;
    loadingStatus = true;
    if (!status) { loading(connectorPanel); loading(chatPanel); }
    try {
      status = await api("/api/codex/status");
      renderConnector(); renderChat();
    } catch (error) {
      status = null;
      [connectorPanel, chatPanel].forEach(function (panel) {
        panel.replaceChildren(el("p", "gcodex-inline-error", error.message), button("Try again", "gcodex-btn", refreshStatus));
      });
      announce("Couldn't load Codex settings.", true);
    } finally { loadingStatus = false; }
  }
  function step(number, title, description) {
    var item = el("li", "gcodex-step");
    return append(item, el("span", "gcodex-step-number", String(number)), append(el("div"), el("strong", "", title), el("p", "", description)));
  }
  function renderConnector() {
    if (tokenNode) { tokenNode.remove(); tokenNode = null; }
    connectorPanel.replaceChildren();
    var connector = status && status.connector || {};
    var url = typeof connector.mcp_url === "string" ? connector.mcp_url : "";
    append(connectorPanel,
      el("p", "gcodex-eyebrow", "Available now"),
      el("h3", "gcodex-heading", "Say it. Make it in Glyph."),
      el("p", "gcodex-description", "Connect your Glyph account to Codex. Ask it to create a note, find your ideas, or turn a rough draft into something ready to share.")
    );
    if (!connector.available || !url) {
      append(connectorPanel, el("p", "gcodex-inline-error", "The Glyph connector is currently unavailable. Please try again shortly."));
      return;
    }
    var card = el("div", "gcodex-card");
    append(card, el("h4", "gcodex-card-title", "Your Glyph connection"), el("p", "", "Add this server URL to Codex’s MCP settings."), copyRow(url, "Server URL"));
    append(connectorPanel, card);
    var steps = el("ol", "gcodex-steps");
    append(steps,
      step(1, "Add Glyph in Codex", "Open Codex Settings → MCP servers. Add a server named glyph using the URL above."),
      step(2, "Sign in and allow access", "Use the server’s sign-in action. Log into Glyph and review the notes access you’re granting."),
      step(3, "Ask for your next note", "Codex can now work with the notes in your Glyph account. Start with a simple request.")
    );
    append(connectorPanel, steps,
      el("blockquote", "gcodex-prompt", "“In Glyph, make me a project plan for launching my portfolio. Include a checklist and a timeline.”")
    );
    var cli = el("details", "gcodex-details");
    append(cli, el("summary", "", "Using the Codex CLI?"), el("p", "", "Run these commands, then approve Glyph access in the browser."),
      command("codex mcp add glyph --url " + url, "Add-server command"), command("codex mcp login glyph", "Sign-in command"));
    append(connectorPanel, cli);

    var advanced = el("details", "gcodex-details");
    append(advanced, el("summary", "", "Advanced · personal access token"), el("p", "", "For clients that support a bearer token. This token grants access to your Glyph notes. Treat it like a password; revoke it below when you finish."));
    var label = el("label", "gcodex-field", "Connection name");
    var nameInput = el("input", "gcodex-input");
    nameInput.type = "text"; nameInput.value = "Codex CLI"; nameInput.maxLength = 80; nameInput.autocomplete = "off";
    append(advanced, append(label, nameInput));
    var generate = button("Create personal token", "gcodex-btn", async function () {
      generate.disabled = true;
      try {
        var token = await api("/api/codex/token", {name: nameInput.value.trim() || "Codex CLI"});
        if (!token || typeof token.token !== "string") throw new Error("Glyph returned an invalid token. Please try again.");
        if (!dialog.open) { await refreshStatus(); return; }
        var tokenValue = token.token;
        var box = el("div", "gcodex-token");
        append(box, el("strong", "gcodex-card-title", "Save your token now"), el("p", "gcodex-token-note", "Shown once. Copy it into your client before you close this panel."), el("code", "gcodex-code", tokenValue));
        var copyToken = button("Copy token", "gcodex-btn", function () { copy(tokenValue, "Personal token"); });
        var hide = button("Done · hide token", "gcodex-btn", function () {
          tokenValue = ""; box.replaceChildren(); box.remove(); tokenNode = null; refreshStatus();
        });
        append(box, copyToken, hide);
        if (token.expires_at) append(box, el("p", "gcodex-token-note", "Expires: " + displayDate(token.expires_at)));
        if (tokenNode) { tokenNode.replaceChildren(); tokenNode.remove(); }
        tokenNode = box; append(advanced, box);
        var connections = status.connector.connections || [];
        if (token.id) {
          connections.push({id: token.id, name: nameInput.value.trim() || "Codex CLI", scopes: ["notes:read", "notes:write"], created: new Date().toISOString()});
          status.connector.connections = connections;
          renderConnections(connectionHost);
        }
        announce("Personal token created. Copy and store it securely.");
      } catch (error) { announce(error.message, true); }
      finally { generate.disabled = false; }
    });
    append(advanced, generate); append(connectorPanel, advanced);
    var connectionHost = el("div");
    append(connectorPanel, connectionHost); renderConnections(connectionHost);
    append(connectorPanel, el("p", "gcodex-fineprint", "Glyph access is tied to your account. Each person connects their own notes and can revoke access here at any time."));
  }
  function displayDate(value) {
    var normalized = typeof value === "number" ? (value < 100000000000 ? value * 1000 : value) : value;
    var date = new Date(normalized);
    return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleDateString(undefined, {month: "short", day: "numeric", year: "numeric"});
  }
  function renderConnections(host) {
    host.replaceChildren();
    var connections = status && status.connector && status.connector.connections || [];
    var heading = el("div", "gcodex-section-head");
    append(host, append(heading, el("h3", "", "Connected clients"), el("span", "gcodex-count", String(connections.length))));
    if (!connections.length) { append(host, el("p", "gcodex-empty", "No clients connected yet. Your connections will appear here after sign-in.")); return; }
    connections.forEach(function (connection) {
      var row = el("div", "gcodex-connection");
      var dot = el("span", "gcodex-connection-dot"); dot.setAttribute("aria-hidden", "true");
      var information = el("div", "gcodex-connection-info");
      var scopes = Array.isArray(connection.scopes) ? connection.scopes.join(" · ") : "Notes access";
      var date = connection.created ? " · " + displayDate(connection.created) : "";
      append(information, el("p", "gcodex-connection-name", connection.name || "Codex connection"), el("p", "gcodex-connection-meta", scopes + date));
      var revoke = button("Revoke", "gcodex-btn gcodex-btn-danger", async function () {
        revoke.disabled = true;
        try {
          await api("/api/codex/revoke", {id: connection.id});
          if (tokenNode) { tokenNode.replaceChildren(); tokenNode.remove(); tokenNode = null; }
          await refreshStatus(); announce("Connection revoked.");
        } catch (error) { announce(error.message, true); revoke.disabled = false; }
      });
      revoke.setAttribute("aria-label", "Revoke " + (connection.name || "Codex connection"));
      append(host, append(row, dot, information, revoke));
    });
  }
  function badge(label, connected) {
    var node = el("span", "gcodex-badge" + (connected ? " gcodex-badge-connected" : ""));
    var dot = el("span", "gcodex-badge-dot"); dot.setAttribute("aria-hidden", "true");
    return append(node, dot, el("span", "", label));
  }
  function renderChat() {
    chatPanel.replaceChildren();
    var chat = status && status.chat || {};
    var connected = Boolean(chat.configured && !chat.approval_required && chat.connected);
    var ready = Boolean(chat.configured && !chat.approval_required);
    var intro = el("div", "gcodex-chat-intro");
    if (!connected) {
      var icon = el("div", "gcodex-chat-icon", "✧"); icon.setAttribute("aria-hidden", "true");
      append(intro, icon, badge(ready ? "Ready to connect" : "Awaiting OpenAI access approval", false),
        el("h3", "gcodex-heading", "A writing partner,\nright here."),
        el("p", "gcodex-description", "Draft with Codex, develop your ideas, and save the result in Glyph without leaving your workspace."));
      var notice = el("div", "gcodex-chat-notice");
      var availability = typeof chat.availability_message === "string" ? chat.availability_message :
        "ChatGPT-plan sign-in inside Glyph needs approved OpenAI access. The chat experience is prepared and will become available when that access is enabled.";
      append(notice, el("p", "", availability));
      if (ready) {
        var signin = button("Sign in with OpenAI", "gcodex-btn gcodex-btn-primary", async function () {
          signin.disabled = true;
          try {
            var result = await api("/api/codex/signin", {});
            var signInUrl = new URL(result.url, window.location.origin);
            if (signInUrl.protocol !== "https:" && signInUrl.origin !== window.location.origin) throw new Error("Glyph returned an invalid sign-in URL.");
            window.location.assign(signInUrl.href);
          } catch (error) { announce(error.message, true); signin.disabled = false; }
        });
        append(notice, signin);
      } else {
        var pendingSignin = button("Sign in with OpenAI", "gcodex-btn gcodex-btn-primary");
        pendingSignin.disabled = true;
        pendingSignin.setAttribute("aria-label", "Sign in with OpenAI, awaiting approved hosted access");
        append(notice, pendingSignin, button("Use Codex with Glyph now", "gcodex-btn", function () { setTab("connect", true); }));
      }
      append(intro, notice);
    } else {
      var accountRow = el("div", "gcodex-chat-account");
      var account = chat.account;
      var accountName = typeof account === "string" ? account : account && (account.name || account.email) || "OpenAI account";
      var disconnect = button("Disconnect", "gcodex-btn gcodex-btn-copy", async function () {
        disconnect.disabled = true;
        try {
          if (requestController) requestController.abort();
          await api("/api/codex/disconnect", {});
          conversation = []; threadId = null; draft = ""; includeContext = false;
          await refreshStatus(); announce("OpenAI account disconnected.");
        } catch (error) { announce(error.message, true); disconnect.disabled = false; }
      });
      append(accountRow, badge("Connected", true), el("span", "gcodex-chat-account-label", accountName), disconnect);
      append(chatPanel, accountRow);
      if (!conversation.length) append(intro, el("h3", "gcodex-heading", "What are we writing?"), el("p", "gcodex-description", "Start something new, or include your current note to work on what’s already there."));
    }
    if (!conversation.length) {
      var starters = el("div", "gcodex-starters");
      [
        ["Make a project plan", "In Glyph, create a project plan with goals, milestones, and a practical checklist."],
        ["Rewrite this note", "Help me rewrite my current Glyph note so it is clear, concise, and easy to read."],
        ["Organize my ideas", "Help me organize my ideas into a useful outline and save it as a new note in Glyph."]
      ].forEach(function (starter) {
        var starterButton = button("", "gcodex-starter", function () {
          if (connected) {
            draft = starter[1];
            var input = chatPanel.querySelector("textarea"); if (input) { input.value = draft; input.focus(); }
          } else copy(starter[1], "Prompt for Codex");
        });
        var arrow = el("span", "gcodex-starter-arrow", connected ? "↗" : "⧉"); arrow.setAttribute("aria-hidden", "true");
        append(starterButton, el("span", "", starter[0]), arrow);
        if (!connected) starterButton.setAttribute("aria-label", "Copy prompt: " + starter[0]);
        append(starters, starterButton);
      });
      append(intro, starters);
      if (!connected) append(intro, el("p", "gcodex-starter-caption", "Copy a starter prompt to try in your connected Codex client."));
      append(chatPanel, intro);
    } else {
      var messages = el("div", "gcodex-chat-messages");
      messages.setAttribute("role", "log"); messages.setAttribute("aria-label", "Conversation with Codex");
      conversation.forEach(function (message) { append(messages, messageElement(message)); });
      append(chatPanel, messages);
    }
    append(chatPanel, composer(connected));
  }
  function messageElement(message) {
    var wrapper = el("div", "gcodex-message gcodex-message-" + (message.role === "user" ? "user" : "assistant"));
    if (message.role !== "user") append(wrapper, el("span", "gcodex-message-label", "Codex"));
    var content = el("span", "gcodex-message-text", message.text || "");
    append(wrapper, content);
    (message.notes || []).forEach(function (note) { append(wrapper, noteLink(note)); });
    return wrapper;
  }
  function scrollChat() {
    var log = chatPanel.querySelector(".gcodex-chat-messages");
    if (log) log.scrollTop = log.scrollHeight;
  }
  function noteLink(note) {
    var link = el("a", "gcodex-message-note");
    var id = typeof note.id === "string" ? note.id : String(note.id || "");
    link.href = "/#/n/" + encodeURIComponent(id);
    append(link, el("strong", "", note.title || "Open note in Glyph"), el("small", "", "Saved in Glyph · open note ↗"));
    link.addEventListener("click", async function (event) {
      if (!id || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      if (typeof window.glyphCodexRefreshNote === "function" || typeof openNote === "function") {
        event.preventDefault();
        dialog.close();
        try {
          if (typeof window.glyphCodexRefreshNote === "function") {
            await window.glyphCodexRefreshNote(id);
            if (typeof openNote === "function") {
              if (typeof activeId === "undefined" || activeId !== id) await openNote(id);
            } else window.location.hash = "/n/" + encodeURIComponent(id);
          }
          else {
            if (typeof loadList === "function") await loadList();
            await openNote(id);
          }
        } catch (_) { window.location.hash = "/n/" + encodeURIComponent(id); }
      }
    });
    return link;
  }
  function composer(connected) {
    var form = el("form", "gcodex-chat-composer");
    var input = el("textarea", "gcodex-composer-input");
    input.rows = 2; input.maxLength = 12000; input.value = draft;
    input.placeholder = connected ? "Ask Codex to draft, rewrite, or create a note…" : "Chat opens after approved OpenAI sign-in is available.";
    input.setAttribute("aria-label", "Message Codex");
    input.disabled = !connected || busy;
    input.addEventListener("input", function () { draft = input.value; });
    var current = context();
    var checkbox = el("input"); checkbox.type = "checkbox"; checkbox.checked = includeContext;
    checkbox.disabled = !connected || !current || busy;
    checkbox.addEventListener("change", function () { includeContext = checkbox.checked; });
    var contextLabel = el("label", "gcodex-context");
    contextLabel.title = current ? "Include saved note: " + current.title : "Open a note to include it";
    append(contextLabel, checkbox, el("span", "", current ? "Include “" + current.title + "”" : "Include current note"));
    var send = button(busy ? "Stop" : "Send ↗", "gcodex-btn gcodex-btn-primary gcodex-send");
    send.disabled = !connected; send.type = "submit";
    if (busy) send.setAttribute("aria-label", "Stop generating");
    append(form, input, append(el("div", "gcodex-composer-footer"), contextLabel, send),
      el("p", "gcodex-composer-caption", connected ? "Your current note is only included when you select it. Review changes before relying on them." : "Prepared preview · messages cannot be sent yet."));
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      if (busy) { if (requestController) requestController.abort(); return; }
      if (connected) sendMessage(input.value.trim());
    });
    input.addEventListener("keydown", function (event) {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); if (connected && !busy) sendMessage(input.value.trim()); }
    });
    return form;
  }
  async function sendMessage(message) {
    if (!message || busy) return;
    var chat = status && status.chat || {};
    if (!chat.configured || chat.approval_required || !chat.connected) return;
    busy = true; draft = "";
    conversation.push({role: "user", text: message});
    var assistant = {role: "assistant", text: "", notes: []}; conversation.push(assistant);
    requestController = new AbortController();
    renderChat(); scrollChat();
    announce("Codex is working…");
    var body = {message: message, csrf: status.csrf};
    if (threadId) body.thread_id = threadId;
    var current = context();
    if (includeContext && current) { body.include_current_note = true; body.note_id = current.id; }
    try {
      var response = await fetch("/api/codex/chat", {
        method: "POST", credentials: "same-origin", cache: "no-store", headers: {"Content-Type": "application/json", "Accept": "text/event-stream"},
        body: JSON.stringify(body), signal: requestController.signal
      });
      if (!response.ok) {
        var errorData = await response.json().catch(function () { return {}; });
        throw new Error(safeError(errorData, "Codex couldn't start this message. Please try again."));
      }
      if (!response.body) throw new Error("This browser cannot stream Codex responses.");
      var reader = response.body.getReader(), decoder = new TextDecoder(), buffer = "", completed = false;
      function processEvent(block) {
        var eventName = "message", lines = [];
        block.split("\n").forEach(function (line) {
          if (line.indexOf("event:") === 0) eventName = line.slice(6).trim();
          else if (line.indexOf("data:") === 0) lines.push(line.slice(5).replace(/^ /, ""));
        });
        if (!lines.length) return;
        var data; try { data = JSON.parse(lines.join("\n")); } catch (_) { return; }
        var type = data.type || eventName;
        if (type === "message.delta") {
          var delta = typeof data.text === "string" ? data.text : typeof data.delta === "string" ? data.delta : "";
          assistant.text += delta;
          var node = chatPanel.querySelector(".gcodex-message-assistant:last-child .gcodex-message-text");
          if (node) node.textContent = assistant.text;
          scrollChat();
        } else if (type === "tool.complete") {
          var note = data.note || data;
          if (note && note.id) { assistant.notes.push({id: note.id, title: note.title}); renderChat(); scrollChat(); }
        } else if (type === "turn.completed") {
          if (typeof data.thread_id === "string") threadId = data.thread_id;
          completed = true;
        } else if (type === "error") throw new Error(safeError(data, "Codex stopped before finishing. Please try again."));
      }
      while (true) {
        var chunk = await reader.read();
        buffer += decoder.decode(chunk.value || new Uint8Array(), {stream: !chunk.done});
        buffer = buffer.replace(/\r\n/g, "\n");
        var separator;
        while ((separator = buffer.indexOf("\n\n")) !== -1) { processEvent(buffer.slice(0, separator)); buffer = buffer.slice(separator + 2); }
        if (chunk.done) break;
      }
      if (buffer.trim()) processEvent(buffer);
      if (!completed) throw new Error("The connection ended before Codex finished. You can send another message to continue.");
      if (!assistant.text && !assistant.notes.length) assistant.text = "Done.";
      announce("Codex finished.");
      if (assistant.notes.length) {
        var selected = context();
        var changed = assistant.notes.find(function (note) { return selected && note.id === selected.id; }) || assistant.notes[0];
        if (typeof window.glyphCodexRefreshNote === "function") await window.glyphCodexRefreshNote(changed.id).catch(function () {});
        else if (typeof loadList === "function") await loadList().catch(function () {});
      }
    } catch (error) {
      if (error.name === "AbortError") {
        if (!assistant.text && !assistant.notes.length) assistant.text = "Generation stopped.";
        announce("Generation stopped.");
      } else {
        if (!assistant.text) assistant.text = error.message;
        announce(error.message, true);
      }
    } finally {
      busy = false; requestController = null;
      renderChat(); scrollChat();
    }
  }

  window.openCodexPanel = function () {
    if (!dialog) createPanel();
    opener = document.activeElement;
    if (!dialog.open) dialog.showModal();
    setTab(selectedTab);
    refreshStatus();
  };
})();
