<p align="center"><img src="icons/192.png" width="76" alt="Glyph app icon"></p>
<h1 align="center">Glyph</h1>
<p align="center"><strong>A Markdown notebook with room to draw.</strong></p>
<p align="center"><a href="#try-it">Try it</a> &nbsp;·&nbsp; <a href="#run-locally">Run locally</a> &nbsp;·&nbsp; <a href="#your-data">Your data</a> &nbsp;·&nbsp; <a href="LICENSE">MIT</a></p>

![A field notebook in Glyph with a shot list, completed tasks and a page sidebar](docs/notebook.png)

*The field notebook brings a route, shot list and color study together on one page.*

Write a field note, add a sketch and turn the next steps into a checklist. Glyph stores notes as Markdown on your server, with drawing data alongside them. Organize related pages into a project or invite someone to work with you.

## Try it

1. Select **New note** and call it **Coastal field notes**.
2. Add a heading and a checklist. Switch to **Draw** to mark up the page, then return to **Write**.
3. Create a second note for your gear and find it from the sidebar.
4. Try **Smart Planner** to organize tasks. Keep the notebook personal or choose who can see a shared page.

| Part of Glyph | What to try |
|---|---|
| Notebook | Markdown, ink, search and linked pages |
| Workspaces | Shared projects and member roles |
| Planning | Tasks, schedules and daily notes |
| Portability | Import notes or export a local copy |

## Run locally

Use Python 3.12 or newer. From a terminal on macOS or Linux, run

```sh
git clone https://github.com/Daksh-Linux/glyph.git
cd glyph
python3 server.py
```

Open [127.0.0.1 on port 8766](http://127.0.0.1:8766/). Create a local account in the browser. The notebook works without an external AI account. Use Linux for the filesystem permission and link-isolation checks. The standalone server uses port 8766 so it can run beside Wire.

## Your data

Keep `users/`, `users.json`, share records and contact messages private. Back up your vault before moving installations. Connected clients and AI providers are optional. Review what you share before authorizing one. Hosted features require separate setup and provider access.

## Checks

```sh
python3 -m unittest test_diary test_planner test_workspaces
node test_planner_ui.js
```

Optional sign-in dependencies are listed in [requirements-chatgpt.txt](requirements-chatgpt.txt). Local tests use disposable accounts. The bundled browser tests require Playwright and a browser.

## License

[MIT](LICENSE) covers the original application code.
