Uploading sources with the SourceFish CLI client
================================================

Watch a video walkthrough:

[![YouTube video showing an example of using the client](https://img.youtube.com/vi/2gYkxGcLPoM/1.jpg)](https://www.youtube.com/watch?v=2gYkxGcLPoM)

## 1. Prepare your repository

### For C/C++ Projects
Clone your repository and generate `compile_commands.json`. See examples of how this can be generated
[here](https://github.com/sourcedotfish/builds?tab=readme-ov-file#how-do-i-generate-compile_commandsjson).

### For Go Projects
Clone your repository and ensure your Go module is properly initialized:

```bash
go mod download
```

### For Python Projects
If your project has a virtualenv, activate it when you run `sourcefish index`, or
keep it in `.venv` in the repository's root: the imports are looked up in it.

## 2. Get the client

Install [uv](https://docs.astral.sh/uv/) and run the client with `uvx`, which
fetches it and keeps it apart from your project's packages:

```bash
uvx sourcefish --help
```

The commands below are written as `sourcefish …`: run them as
`uvx sourcefish …`.  You can also install the client with pip, in a virtualenv:
`pip install sourcefish`.

## 3. Register the repository

In your git repository run:

```bash
sourcefish init
```

It asks you to confirm the repository's root directory (by default the root of
the git checkout you are in), its `origin` remote, a name, the language (C/C++,
Go or Python) and whether the repository is public, which means anyone can
browse the code you index, or private.  It suggests each.  To give them all at
once and be asked nothing:

```bash
sourcefish init --yes --name my-repo --lang c --public
```

The first time you use the client, it opens the web browser, where you sign in
and authorize it.  `sourcefish login` does that on its own, and says who you
are signed in as; `sourcefish login --force` signs in again, for instance as
another account.  `sourcefish logout` ends the sign-in on this computer; the
web app lists every app signed in to your account, under
[Apps and tokens](https://app.source.fish/apps-and-tokens), and can end the
sign-in of any of them.

If the repository is registered already, because you added it in the web app
or ran `sourcefish init` in another checkout, bind this checkout to it instead:

```bash
sourcefish bind my-repo
```

Without a name, `sourcefish bind` lists your repositories to choose from.

Both commands keep the repository's id in `.sourcefish/repo.json` in the
repository's root directory.  The commands below look for it in the directory
you run them in and those above it.

## 4. Index the code

In your git repository run:

```bash
sourcefish index
```

For C/C++ it uses every `compile_commands.json` in the repository, those in
build directories included.  Where several of them compile the same file, the
one in the directory you run it in, or nearest above it, counts.  For Go and
Python we will scan the repo for modules, package parse results and send the
code for indexing.

Once the upload finishes, indexing starts.  The command waits for it, says how
it goes and ends with the address of the code's map, or with an error if
indexing fails.  With `--nowait` it ends when the code is sent.

`sourcefish index` parses the language the repository was registered with;
`-l c`, `-l go` or `-l python` overrides it.  With `--repo-id ID` it indexes
into another of your repositories than the bound one.  `sourcefish upload`, the
command's previous name, still works.

If the branch, or the pull request named with `--pr`, has the current commit
indexed already, there is nothing to send and the command says so.  `--force`
indexes it again, e.g. after installing dependencies that were missing.

`sourcefish status` shows which repository the checkout is bound to, whether
its current commit is indexed, under this branch or another one, and what to do
next (`--json` for scripts).


Non-interactive authentication
==============================

In case you need to run the upload in an environment where the browser
authentication flow is not suitable (e.g. a CI build), give the CLI an access
token instead.

1.  In "Settings" go to
    [Apps and tokens](https://app.source.fish/apps-and-tokens).
2.  Create a new token: to index, it needs to see and register your
    repositories and to upload code (the permissions selected by default).  Choose
    how long it lasts, and save its text to a file.
3.  Point the CLI to the file with `--token-path`, e.g.:
    ```
    sourcefish bind my-repo --token-path /path/to/token
    sourcefish index --token-path /path/to/token
    ```
    Or put the token itself in the environment variable `SOURCEFISH_TOKEN`.

    A fresh checkout, such as a CI build's, is not bound to a repository:
    run `sourcefish bind` in it as above, pass `--repo-id` to
    `sourcefish index`, or commit `.sourcefish/repo.json`.

To index a pull request, name it and the branch it is to be merged into:

```bash
sourcefish index --pr pr-12 --base main
```

SourceFish compares it with the latest build of that branch and shows what it
changes.  The branch has to be indexed first, and builds of pull requests have to
be enabled for your account.


GitHub Actions
==============

This repository is also a GitHub action, which indexes your branches and pull
requests as they change.

1.  Create an access token as above and add it to your GitHub repository as a
    secret named `SOURCEFISH_TOKEN`.
2.  Commit `.sourcefish/repo.json`, which `sourcefish init` or `sourcefish bind`
    made, or give the action the repository's id and language as inputs.
3.  Add a workflow, e.g. `.github/workflows/sourcefish.yml`:

    ```yaml
    name: SourceFish
    on:
      push:
        branches: [main]
      pull_request:
        branches: [main]

    permissions:
      contents: read
      id-token: write   # for the indexing status, see below

    # a new push to a pull request replaces the run of the one before
    concurrency:
      group: sourcefish-${{ github.ref }}
      cancel-in-progress: true

    jobs:
      index:
        runs-on: ubuntu-latest
        steps:
          - uses: actions/checkout@v7
          # prepare your language here (see below), then:
          - uses: sourcedotfish/cli@v2
            with:
              token: ${{ secrets.SOURCEFISH_TOKEN }}
    ```

A pull request is indexed as `pr-` and its number, such as `pr-12`, and
compared with the latest build of the branch it goes into, so have the workflow
index that branch too.  What is indexed is what GitHub checks out: the pull
request merged into the branch.  The pull request's title, author and
description are sent along, as they are when the workflow starts, and shown
with its changes.

To see the indexing status with the commit's other checks, install the
SourceFish GitHub app on the repository and let the workflow have
`id-token: write`, as above: the token proves to SourceFish which repository
the code comes from.  The rest works without either.

Pull requests from forks and from Dependabot are passed over, as GitHub gives
them no secrets.  Do not use `pull_request_target` to get around that: it would
give the token to code you have not reviewed.

| Input               | Meaning                                                              |
| ------------------- | -------------------------------------------------------------------- |
| `token`             | Required: the access token.                                          |
| `repo-id`           | The SourceFish repository.  Default: the one in `.sourcefish/repo.json`. |
| `lang`              | `c`, `c++`, `go` or `python`.  Default: that of `.sourcefish/repo.json`, or `c`. |
| `working-directory` | Directory to index from.  Default: the root of the checkout.         |
| `system`            | `true` to collect system-wide dependencies.                          |
| `wait`              | `false` to end the step once the code is sent.  Default: wait until it is indexed, and fail if that fails.  Waiting takes up the runner. |

The action brings its own Python and the client.  Prepare the rest in the steps
before it:

*   **C/C++**: generate `compile_commands.json`, anywhere in the checkout, and
    leave the libraries' headers installed.
*   **Go**: `actions/setup-go`, then `go mod download`.
*   **Python**: install your project's dependencies into `.venv` in the
    repository's root, or activate their virtualenv through `VIRTUAL_ENV`.


Using SourceFish from Claude Code
=================================

[Claude Code](https://claude.com/claude-code) can work with SourceFish through
SourceFish's MCP service.  Once it is connected, Claude can:

*   follow your code by definition and use instead of searching text: find a
    symbol, read a definition, list the places a symbol is used, and see what
    a function uses and what uses it;
*   read your code maps, including which node or line you have selected;
*   explain something by drawing it: it puts code nodes, arrows and notes on a
    map you have open in the browser, and the map updates as Claude writes.

## 1. Connect Claude Code

In the checkout of the repository, run:

```bash
uvx sourcefish setup-claude
```

This checks that the service answers and registers it with Claude Code under
the name `sourcefish` (it runs `claude mcp add-json` for you and prints the
command).  Then Claude Code signs in to the service: it opens the browser,
where you authorize it (it runs `claude mcp login sourcefish`).  Whenever Claude
Code connects, it runs `uvx sourcefish mcp-headers`, which tells the service the
repository the checkout is bound to, or in a checkout that is not bound, the
URL of its `origin` remote without any user name or password in it.  That is
how the service knows which repository you mean.

## 2. Index the repository

Index the repository as described above, or ask Claude to: the service tells it
how to use the `sourcefish` command, so it can register the repository, bind it,
index it and check on it with `sourcefish status`.  For C and C++ it can also
make the `compile_commands.json`.  It asks you before it registers a
repository.

Claude sees the code as of the commit you indexed, so index it again after
larger changes.  It is told which commit that is, so it can compare it with
your checkout.

| Option            | Meaning                                                              |
| ----------------- | -------------------------------------------------------------------- |
| `--repo-id ID`    | Work on this SourceFish repository, instead of the bound one or the one found by the checkout's `origin`. |
| `--scope local`   | Default: connect in this directory only, private to you.             |
| `--scope user`    | Connect in all your projects.  No repository is sent then (unless you give `--repo-id`): Claude selects it by the checkout it works in. |
| `--scope project` | Write the connection to `.mcp.json` in this directory, to commit and share.  Claude Code asks each person to approve it. |
| `--replace`       | Overwrite an existing connection in the same scope.                  |

## 3. Use it

Start `claude` in the repository.  `/mcp` lists `sourcefish` and its tools.
Then ask about the code, for example:

*   "Using SourceFish, where is `parse_request` called from?"
*   "Show me on a SourceFish map how an upload gets from the API handler to
    the indexer."
*   "Look at my map 'auth flow' and explain the function I have selected."

Claude Code keeps its sign-in to the service and renews it while you work.  To
sign in again, for instance as another account, use `/mcp` in Claude Code:
select `sourcefish` and choose Re-authenticate.  The `sourcefish` command has a
sign-in of its own, for registering and indexing (`sourcefish login`).

To disconnect, run `claude mcp remove sourcefish`.
