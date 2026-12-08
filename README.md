Uploading sources with the territory.dev CLI client
===================================================

Watch a video walkthrough:

[![YouTube video showing an example of using the client](https://img.youtube.com/vi/2gYkxGcLPoM/1.jpg)](https://www.youtube.com/watch?v=2gYkxGcLPoM)

## 1. Prepare your repository

### For C/C++ Projects
Clone your repository and generate `compile_commands.json`. See examples of how this can be generated
[here](https://github.com/territory-dev/builds?tab=readme-ov-file#how-do-i-generate-compile_commandsjson).

### For Go Projects
Clone your repository and ensure your Go module is properly initialized:

```bash
go mod download
```

### For Python Projects
If you created a virtualenv for your project, we recommend you install and run `territory` with
it activated.

## 2. Add a new repo in the territory.dev interface

Go to settings,

![](./doc/Screenshot%202024-08-22%20at%2008.54.51.png)

find the "[Add](https://app.territory.dev/repos/new)" button under
Repositories,

![](./doc/Screenshot%202024-08-22%20at%2008.56.12.png)

enter repository details, choose the "Uploaded" option, and select the appropriate language (C/C++ or Go),

![](./doc/Screenshot%202024-08-22%20at%2008.57.26.png)

create the new repository by clicking "Save".

## 3. Install the client

Install with pip within a Python virtualenv:

```
pip install territory
```

## 4. Run the upload

### For C/C++ Projects
In the directory containing `compile_commands.json` run:

```bash
territory upload --repo-id $YOUR_REPOSITORY_ID -l c
```

### For Go and Python Projects
In your git repository run:

```bash
# Go:
territory upload --repo-id $YOUR_REPOSITORY_ID -l go

# Python:
territory upload --repo-id $YOUR_REPOSITORY_ID -l python
```
We will scan the repo for modules, package parse results and send the code
for indexing.

The specific command containing the repository ID can be found in repository
settings under "Recent builds".

First time you use the client, we will open the web browser and you will be
asked to authenticate the client in the web app.

Once the upload finishes, indexing will start.


Non-interactive authentication
==============================

In case you need to run the upload in an environment where the browser
authentication flow is not suitable (e.g. a CI build), you can provide
the necessary token manually.

1.  In "Settings" go to to
    [Upload tokens](https://app.territory.dev/upload-tokens).
2.  Create a new token and save its text to a file.
3.  Point the CLI to the file by adding the `--upload-token-path`, e.g.:
    ```
    territory upload \
        --upload-token-path /path/to/token \
        --repo-id $YOUR_REPOSITORY_ID
    ```


Using Territory from Claude Code
================================

[Claude Code](https://claude.com/claude-code) can work with Territory through
Territory's MCP service.  Once it is connected, Claude can:

*   follow your code by definition and use instead of searching text: find a
    symbol, read a definition, list the places a symbol is used, and see what
    a function uses and what uses it;
*   read your code maps, including which node or line you have selected;
*   explain something by drawing it: it puts code nodes, arrows and notes on a
    map you have open in the browser, and the map updates as Claude writes.

## 1. Index the repository

Upload the repository as described above.  Claude sees the code as of the
commit you uploaded, so upload again after larger changes.  It is told which
commit that is, so it can compare it with your checkout.

## 2. Connect Claude Code

In the checkout of the repository, run:

```bash
territory setup-claude
```

This checks that the service answers and registers it with Claude Code under
the name `territory` (it runs `claude mcp add` for you and prints the
command).  The registration carries the URL of the checkout's `origin` remote,
without any user name or password in it, which is how the service knows which
indexed repository you mean.

| Option            | Meaning                                                              |
| ----------------- | -------------------------------------------------------------------- |
| `--repo-id ID`    | Work on this Territory repository, instead of the one found by the checkout's `origin`. |
| `--scope local`   | Default: connect in this directory only, private to you.             |
| `--scope user`    | Connect in all your projects.  No repository is registered then (unless you give `--repo-id`): Claude selects it by the checkout it runs in. |
| `--scope project` | Write the connection to `.mcp.json` in this directory, to commit and share.  Claude Code asks each person to approve it. |
| `--replace`       | Overwrite an existing connection in the same scope.                  |

## 3. Use it

Start `claude` in the repository.  `/mcp` lists `territory` and its tools.
Then ask about the code, for example:

*   "Using Territory, where is `parse_request` called from?"
*   "Show me on a Territory map how an upload gets from the API handler to
    the indexer."
*   "Look at my map 'auth flow' and explain the function I have selected."

Public repositories and public maps work without signing in.  For anything
else Claude asks you to sign in: the web app's authorization page opens in
your browser and you confirm there, as for the VS Code extension.

To disconnect, run `claude mcp remove territory`.
