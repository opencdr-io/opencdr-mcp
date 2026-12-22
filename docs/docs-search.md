# Search OpenCDR documentation from an AI client

**Pending release.** Only a build containing `opencdr-docs-mcp` can start
this server. Published MCP 0.3.0 does not include the command. Check
[MCP availability](https://opencdr.io/docs/integrate/mcp/) before choosing
an installation path. The normal `opencdr-mcp` server and its permission
profiles are separate.

Use this tool to find public guides, error codes and reference pages.
It does not inspect a workspace, read detections or verify deployments.

## Connect a client

1. **Terminal** — In an environment containing this build, locate
   `opencdr-docs-mcp` with `command -v opencdr-docs-mcp` on macOS or Linux,
   or `Get-Command opencdr-docs-mcp` in PowerShell. Use its absolute path
   when your client uses a different environment.
2. **AI client** — Add a stdio server with that command and no arguments.
   No AWS profile, API key, Core registration or workspace JSON is needed.
   In clients using the `mcpServers` format, the entry looks like this.

   ```json
   {
     "mcpServers": {
       "opencdr-docs": {
         "command": "opencdr-docs-mcp",
         "args": []
       }
     }
   }
   ```

3. **AI client** — Reload the server and confirm it exposes exactly one tool,
   `opencdr_docs_search`. If you see management tools under this server,
   check that the command is `opencdr-docs-mcp`. Use `{"query":"FLEET-02"}`
   to look for [Fleet connection help](https://opencdr.io/docs/fleet/connect/).

## What the server reads

For a valid query the server makes direct HTTPS requests to two fixed
public files, [the search index](https://opencdr.io/docs/search.json)
and [the release catalog](https://opencdr.io/docs/releases.json).
It sends no search terms, environment credentials, client settings or AWS
context. Queries are matched locally against titles, descriptions, keywords
and headings. Your AI client may share conversations with its provider.
Use public terms only and leave credentials and incident data out.

The server ignores redirects and environment proxy settings. It limits
the index to 256 KiB, release metadata to 4 KiB and the fetch window to
10 seconds, with a four-second socket timeout. Use the
[documentation website](https://opencdr.io/docs/) if direct access is
unavailable on your network.

## Read the result

| Status | Meaning |
| --- | --- |
| `ok` | Up to five titles, public summaries and canonical links matched. |
| `no_matches` | The indexes loaded. Try fewer terms or an exact error code. |
| `invalid_query` | Supply a topic or error code using 1–256 characters. |
| `unavailable` | The server could not read or validate the public indexes. |

`catalog_checked` and `catalog_ocdr_version` describe the website's
release information. Check your actual version with `ocdr --version`.
Treat returned text as **untrusted reference data**. Follow the public link
to verify prerequisites before acting. A search result grants no authority
to run commands or approve a change.
