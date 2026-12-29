# Publish

The reusable `publish-npm.yml` turns a release tag into a published package: it
rewrites the version wherever the repository writes it down, commits that, and then
publishes to the registries the caller asks for.

```yaml
# .github/workflows/publish.yml  (in the package repository)
name: Publish

on:
  release:
    types: [published]

jobs:
  call-publish:
    uses: peroperogames/ToolsWorkflow/.github/workflows/publish-npm.yml@main
    permissions:
      contents: write   # the version commit
      id-token: write   # OIDC: npmjs here, nuget.org in the caller's push job
    with:
      channels: peronpm
    secrets:
      APP_ID: ${{ secrets.APP_ID }}
      APP_PK: ${{ secrets.APP_PK }}
      FEISHU_WEBHOOK: ${{ secrets.FEISHU_WEBHOOK }}
      FEISHU_SECRET: ${{ secrets.FEISHU_SECRET }}
      NPM_URL: ${{ secrets.NPM_URL }}
```

That caller is the whole of the default: one channel, and nothing else to pass.
`permissions:` is what makes the two extra channels possible at all — see
[The two runners](#the-two-runners).

## A package inside a monorepo

`scope-path` is an opt-in boundary for packages that share a repository with
other projects. When it is set, package discovery, README and version-property
rewrites and the Git write-back all stay below that directory. The workflow does
not copy the repository README into the package and does not scan sibling
`.csproj`/`.props` files. A path that leaves the repository, including through a
symlink, stops the run.

For a tag whose name carries a package prefix, pass `release-version` separately
from `release-tag` (for example `1.2.3` and `unity-bridge/v1.2.3`), and name the
branch that receives the version commit with `target-branch`. The scoped writer
creates a version-only commit when needed, fast-forwards the target branch,
moves only that exact release tag, and verifies the tag points at the final
commit. A retry checks the branch and tag independently instead of creating a
second version commit. The tag is therefore mutable by the publisher; do not use
it as an immutable source identity.

`tools-ref` pins the checkout of the ToolsWorkflow scripts used by a scoped run
to the same immutable commit as its caller. It is optional so existing callers
retain the default-branch checkout behavior.

## Channels

`channels` is a comma-separated list. **PeroNPM is the default**, because it is the
registry these packages are read from, so it is what a release publishes when the
caller says nothing at all. The repositories that already call this workflow need no
change to keep publishing to PeroNPM alone.

| Channel | Publishes | Authenticates with |
| --- | --- | --- |
| `peronpm` | The npm package to the PeroNPM registry (`NPM_URL`), which is where OpenUPM and the install snippets read it from. | The `npm login` that already lives in the runner user's `~/.npmrc`. |
| `npmjs` | The same tarball to `registry.npmjs.org`. | OIDC trusted publishing — no token, nothing to rotate. |
| `nuget` | `dotnet pack` of the project the caller names, into the run's `publish-packages` artifact. The **calling workflow** pushes it to nuget.org. | OIDC trusted publishing through `NuGet/login`, from a job of the caller's own — see [NuGet and reusable workflows](#nuget-and-reusable-workflows). |

```yaml
    with:
      channels: peronpm,npmjs,nuget
      nuget-project: Core/PeroTools2.AccessKing.Core.csproj
```

`nuget` is the one channel this workflow only prepares: it packs the packages and
stops. The calling workflow pushes them from a job of its own, because nuget.org
cannot match a policy against a job defined in a reusable workflow — the section
after this one is why, and shows the job.

**The first release of a new npm package needs one token, once.** npm attaches a
trusted publisher to a package, so a package that does not exist has nothing to
trust — and a tokenless publish cannot create one. `NPMJS_BOOTSTRAP_TOKEN` (repo
secret, granular token with publish rights) is read only after the trusted publish
has failed: it creates the package once, the step says so in the log, and every
release after that goes through OIDC. Delete the secret after that first release. A
`0.0.0` placeholder version is the other way to create the package, and it stays in
the version history forever — which is why this exists.

The two extra channels are opt-in and stay opt-in: publishing to somebody else's
registry cannot be taken back. A channel name that is not in the table above fails
the run before anything is built — publishing to PeroNPM because `npmjs` was
misspelled would be the worst of both.

A list without `peronpm` is legal and means exactly that: `channels: nuget` packs
for NuGet and nothing else. Each channel owns its prerequisites, so a caller that
uses one need not supply the others'; what a channel is missing is reported by
`resolve_channels.sh`, by name, before anything is built.

## NuGet and reusable workflows

nuget.org matches its trusted publishing policy against the `job_workflow_ref`
claim of the OIDC token — the workflow file the job is **defined in**. npm matches
`workflow_ref`, which names the workflow that was **called**, so a reusable
workflow can publish to npmjs for its caller but can never publish to nuget.org for
it: the claim names this repository, while the policy lives in the package's own.
That is [NuGet/login#6](https://github.com/NuGet/login/issues/6), and the validator
behind it is described in
[NuGetGallery#11000](https://github.com/NuGetGallery/issues/11000). `NuGet/login`
is only where the 401 surfaces; no input to it changes the claim.

A composite action changes no claim. The job that runs it is still defined by the
caller's workflow, so the policy is matched against the file that holds the
`uses:` line — which is the file the policy names. The NuGet half of a release
therefore lives in `.github/actions/publish-nuget`, and every repository calls it
from one job:

```yaml
  push-nuget:
    needs: call-publish
    if: needs.call-publish.outputs.nuget == 'true'
    runs-on: ubuntu-latest
    permissions:
      id-token: write   # the token nuget.org reads is minted by this job
      actions: read     # the artifact this run packed
    steps:
      - uses: peroperogames/ToolsWorkflow/.github/actions/publish-nuget@main
        with:
          user: Peropero
```

That job is the whole of a repository's NuGet publishing: it downloads the
`publish-packages` artifact, exchanges the job's identity for a key that lives an
hour and works once, and pushes every `.nupkg` in it — `--skip-duplicate`, three
attempts each. Nothing else is configured per repository. `package-path` pushes a
directory of packages instead of this run's artifact, and `source` names a feed
other than nuget.org.

The tag rules still apply: `outputs.nuget` comes from `channels_for_tag.sh`, so a
`1.2.3-base` or a prerelease leaves the caller's job skipped, and the pack still
takes its version from the tag.

**What this cannot fix is the notification.** The `notify` job of this workflow
cannot see a job in the calling workflow, so a release with `nuget` on is announced
when the channels here are green — before the caller's job has run. A push that
then fails is a red job in the same run, not a missing message.

## When a release does not start at all

A reusable workflow that GitHub cannot load produces no jobs and one sentence — "This run
likely failed because of a workflow file issue" — which names neither the file nor the
line. Asking the workflow to load itself says the rest: add a `workflow_dispatch` job that
`uses: ./.github/workflows/publish-npm.yml` in the workflow's own repository and dispatch
it, and GitHub prints the parse errors before anything runs:

```
(Line: 293, Col: 13): Unexpected value ''
(Line: 454, Col: 13): Unexpected value ''
```

That was an `env:` left with nothing under it. The other load-time mistake seen here was a
`#` line inside an `if: >-` block, where YAML keeps the `#` as part of the expression.
`check_publish_workflow.py` refuses both.

## What the caller does not have to say

Two things a caller used to name are answered by the repository, because they are the
same in every repository here and a wrong value fails late — as a version that silently
did not change:

- **the package directory** — the shallowest directory whose `package.json` has a name
  (`package_dir.sh`);
- **the project the nuget channel packs** — the only one that is not
  `IsPackable=false`, or the solution holding them when there is more than one
  (`nuget_project.sh`).

The nuget.org profile is a third, and it moved: `nuget-user` was an input of this
workflow, and is now `user` on `.github/actions/publish-nuget`, in the caller's job —
the only one that can push. Still one line per repository.

The first two are resolved in one step before anything is packed, written to `$GITHUB_ENV`
as `PACKAGE_DIR` (relative), `PACKAGE_ROOT` (absolute) and `NUGET_PROJECT`, and the steps
that work inside the package move into it themselves: a job default cannot read a value
another step produced. Naming any of them still works and wins over the guess.

`unity-plugin-project` is not one of them. Which assembly the Unity package ships can be
matched to a project, but the **configuration** it has to be built in cannot: AccessKing
compiles a different assembly in its `Unity` configuration than in `Release`, and a wrong
guess ships the wrong binary silently.

## OpenUPM

OpenUPM builds a package from a **tag**, and it takes that tag as the version: it compares
the tag against `package.json` at that commit and refuses the build when they differ
(`E811 package.json version does not match release version`). A release is therefore
tagged with the version itself, and the version commit this workflow pushes carries the
same `package.json`, so there is nothing to reconcile.

A base release — `1.2.3-base`, the tag a person creates and the one the repository's
tag Ruleset guards — is published to PeroNPM alone and announced. So is a variant
(`1.2.3-android-variant`), except that a variant is not announced: it is the same source
built for another target. Only a tag with no suffix at all reaches npmjs.org and
nuget.org, whose version numbers cannot be taken back.

For OpenUPM, tell it to ignore the tags it cannot read with `gitTagIgnore: '-base$'` in
the package's metadata, and give it the version tag: `1.2.3` on the commit that carries
`package.json` `1.2.3` (the version commit this workflow pushes).

## What goes where

The npm channels and the NuGet channel carry **different artifacts from the same
release**, and nothing is published to the wrong one:

| Artifact | Where it comes from | Who gets it |
| --- | --- | --- |
| The Unity package — the tarball of `working-directory`, exactly what `npm pack` produces there | `npm pack` after the version bump | PeroNPM and npmjs (the same bytes) |
| The README shown on the npm page | the repository's `README.md`, copied into the package just before packing | inside the Unity tarball, never in the commit |
| The .NET package(s) | `dotnet pack` of `nuget-project` | nuget.org, by the calling workflow's job |
| The assembly the Unity package ships, if it ships a precompiled one | rebuilt from `unity-plugin-project` at release time, copied into the package by that project's own target | inside the Unity tarball, and in the version commit |

npm renders the README that is **inside the tarball**, and the tarball is the package
directory: a repository whose README lives at its root therefore publishes a package
with an empty page. So the root README is copied into the package at release time —
after the version commit, so it is never part of the commit, and only when the package
does not have a README of its own (one that does keeps it).

The last row is the one that used to drift: a DLL committed under the package carries
the version it was built with, and bumping `<AssemblyVersion>` in the project changes
nothing about a file that is already built — so the release shipped the previous
build's binary while the NuGet package of the same version, built from source, carried
the new one. Set `unity-plugin-project` and the publish rebuilds it in
`unity-plugin-configuration` (`Unity` by default, the configuration whose target copies
the assembly into the package), after the version bump and before the commit, so the
refreshed DLL, `.pdb` and `.xml` land in the same version commit and in the tarball.

```yaml
    with:
      unity-plugin-project: Core/PeroTools2.AccessKing.Core.csproj
```

Only files that already belong to the package are added to the commit; the packaging's
own changes (a folder renamed with `~`, its `.meta` deleted) sit under the same
directory and stay out.

## The two runners

The work is split over two jobs because it has to be:

| Job | Runs on | Does |
| --- | --- | --- |
| `publish` | the self-hosted runners (`build-server`, `unitypkg-share`) | the version bump, the commit and push, the PeroNPM publish, and packing the artifacts the other registries receive |
| `external` | `ubuntu-latest` | publishes the npm tarball to npmjs over OIDC |
| `push-nuget` | `ubuntu-latest`, in the **calling** workflow | publishes the `.nupkg` files to nuget.org over OIDC, through `.github/actions/publish-nuget` |
| `notify` | `ubuntu-latest` | the Feishu message, once both of the workflow's jobs are green |

**npm trusted publishing does not accept self-hosted runners.** npm's docs list
GitHub Actions "GitHub-hosted runners" as the supported case and say self-hosted
support is still planned, so a package published from our own runners can never
authenticate with OIDC — it can only fall back to a token, which is the thing being
retired. That single constraint is why npmjs lives in a second job on a
GitHub-hosted runner, and why that job receives packages as artifacts instead of
building them.

nuget.org has the opposite constraint, and a harder one: it reads a claim that
names the file the job is defined in, so the push cannot happen in this
repository's workflow at all — it is a job in the calling workflow, one per
repository, that calls the composite action. See
[NuGet and reusable workflows](#nuget-and-reusable-workflows).

`id-token: write` has to come from the **calling** job. GitHub only issues an OIDC
token to a job that asks for it, and a called workflow cannot grant itself
permission the caller did not give; without it the `external` job stops at its first
step, and the caller's `push-nuget` job has no identity to exchange.

## Set up once per repository

Four things live in the calling repository, and none of them can be done from this
one.

1. **`permissions: id-token: write`** on the calling job, as in the example above.

2. **`repository.url` in `package.json`** must name the GitHub repository —
   `https://github.com/peroperogames/<repo>` — because npm refuses a trusted publish
   whose manifest points somewhere else (it reports `E422`, and the message talks
   about provenance rather than the field). The publish warns about a missing or
   mismatched value as soon as it can read the tarball.

3. **The trusted publisher**, on the package's page:
   - **npmjs**: `npmjs.com` → the package → Settings → Trusted publishing → GitHub
     Actions. Fill in Organization or user (`peroperogames`), Repository, and
     **Workflow filename = the CALLING workflow's file** (`publish.yml`, name only,
     no path). Environment may stay empty. Then tick the allowed actions: **npm
     publish** (and, if wanted, `npm dist-tag`). New configurations default to
     staging only, and a `npm publish` from CI against such a publisher is refused —
     with `npm publish` ticked the release is unattended, without it every release
     waits for a maintainer's 2FA approval through `npm stage approve`. That is a
     real choice, not a formality.
   - **nuget.org**: `nuget.org` → username → Trusted Publishing → Add policy.
     Repository Owner, Repository, Workflow File (**file name only**, e.g.
     `publish.yml` — the CALLING workflow's file; this repository's
     `publish-npm.yml` can never match, see
     [NuGet and reusable workflows](#nuget-and-reusable-workflows)), optional
     Environment, and the scope: **publish new packages** and **publish new
     versions**, with a glob for the package ids if wanted.

4. **The `push-nuget` job**, when the `nuget` channel is used — the ten lines in
   [NuGet and reusable workflows](#nuget-and-reusable-workflows). Without it a
   release is green and nuget.org receives nothing; the run says so in its summary.

For a `workflow_call`, the two registries read different claims:

- npmjs validates **`workflow_ref`**, the CALLING workflow's file. That is npm's
  documented behaviour, and it is what the `external` job prints before it
  publishes.
- nuget.org validates **`job_workflow_ref`**, the file the job is **defined in**. For
  the push that is the caller's file, because the job is the caller's; a job in this
  workflow would claim `publish-npm.yml` here, which is why there is none.

The `external` job decodes its own claims and prints both, so the values can be read
off a run instead of guessed:

```
calling workflow: peroperogames/AccessKing/.github/workflows/publish.yml@refs/tags/0.4.0-base
this job's file:  peroperogames/ToolsWorkflow/.github/workflows/publish-npm.yml@refs/heads/main
```

**A new npm trusted publisher must complete its first successful publish within two
days**, or the configuration expires and has to be created again.

## The first release of a package

A trusted publisher is configured on the package's page, so the package has to exist
first. The first publish of each package is therefore done by hand, once, from the
exact artifact the release built:

1. Release with `channels: peronpm`. Every run uploads `publish-packages` as an
   artifact, so nothing extra is needed for this step.
2. Download `com.prpr.<name>-<version>.tgz` from the run.
3. On a machine with your npm login: `npm publish ./com.prpr.<name>-<version>.tgz`
   (2FA prompt, no token involved).
4. Configure the trusted publisher as above, and tick **npm publish**.
5. Publish a release within two days, or the configuration expires.
6. After a tokenless release is green, set the package's Settings → Publishing
   access to **"Require two-factor authentication and disallow tokens"**.

Doing it this way keeps the first publish and every later one the same bytes, and
never creates a long-lived credential. npm is retiring the old path anyway: bypass-2FA
tokens with direct-publish access lose the ability to publish new versions in
**January 2027**, and its own token page now steers you to "Read and write (stage
only)".

## The version, and where it is written down

The tag names the version, and one rule reads it — `publish/version_from_tag.sh`,
sourced by both the packaging and the NuGet step, so a release cannot publish two
different versions of itself:

| Tag | Version |
| --- | --- |
| `0.3.0` | `0.3.0` |
| `v0.3.0` | `0.3.0` |
| `0.3.0-base` | `0.3.0` |
| `0.3.0-android-variant` | `0.3.0-android-variant` |
| anything else | the run stops, naming the tag |

That version is then written into every place the repository repeats it:

1. `package.json` — `version`, and the package name is moved under
   `expected-package-prefix` if it is not already there. (A publish with no prefix
   at all is refused: it would name the package `.com.prpr.accessking`.)
2. `README.md` — only the lines that name this package: the `"pkg": "x.y.z"` of an
   install snippet becomes the version, and a `git#…` reference becomes the tag
   itself, because `0.3.0` and `v0.3.0` are not the same string to a consumer.
   Other packages' versions on the same page are left alone. Both READMEs are
   looked at — the package's own, which npm shows, and the repository's, which is
   where a package whose manifest lives in a subdirectory usually writes its
   install snippets.
3. `*.csproj`, `*.props`, `*.targets` — `<Version>`, `<PackageVersion>` and
   `<InformationalVersion>` become the version; `<AssemblyVersion>` and
   `<FileVersion>` become its numeric core (`0.3.0`, also for
   `0.3.0-android-variant`), because those two cannot carry a prerelease label.
   The scan covers the whole repository, not just `working-directory`: the .NET
   side of a package sits beside the package directory rather than inside it
   (AccessKing's manifest is in `Unity/`, its project at `Core/`).

All of it lands in one commit, `chore: update package version to <version>.`, on the
branch the release was cut from. The commit is made with `--only` and the exact
paths above, because the packaging has already moved folders and deleted `.meta`
files in the working tree and anything else staged at that moment must not be swept
in. If nothing needs rewriting the commit is skipped and the run carries on.

Those three steps — the two rewrites and the commit — run from the **repository
root**, with the manifest read through `working-directory`. Git resolves a
pathspec against the current directory, so a bump that has to name `Unity/package.json`
and `Core/…csproj` in the same commit cannot run from inside `Unity/`.

## What the run does, in order

| Step (job) | What and why |
| --- | --- |
| Resolve the publish channels (`publish`) | Validates `channels` and what each named channel needs, prints `Publishing to: …`, and hands the three flags to the other jobs as this job's outputs. |
| Pack the NuGet packages (`publish`) | Runs before the folders are renamed: `changefoldername.sh` puts a `~` on the folders `package.json` refers to, so a project inside one would no longer be at the path the repository names. The version is passed on the command line, which is a global property and therefore wins over the properties that are only bumped later. |
| Change folder name, Package preprocess, Update the README's version, Update the assembly version properties (`publish`) | The packaging and the version rewrite, see above. The rewrites run from the repository root so the .NET project and the repository README are reachable. |
| Rebuild the assembly the package ships (`publish`) | Only with `unity-plugin-project`: the project is built in `unity-plugin-configuration` after the properties are bumped, so the DLL inside the package carries the release's version. The refreshed files join the version commit. |
| Commit version update, Push changes (`publish`) | The one commit, rebased onto the branch tip so the push is a fast-forward, then the tag is moved to it. |
| Give the package the repository's README (`publish`) | npm shows the README inside the tarball, so the repository's is copied into the package directory — after the commit, so it never lands in it, and only when the package has none of its own. |
| Check the PeroNPM login, Publish to PeroNPM (`publish`) | `npm whoami` first, so a missing login fails here instead of after three publish attempts. |
| Collect the packages, Upload the packages (`publish`) | `npm pack` of the packaged tree plus the `.nupkg` files, into one `publish-packages` artifact. This is also what you download for a first, manual publish. |
| Report the identity this job publishes under (`external`) | Decodes the OIDC claims and prints the repository and both workflow refs, so a trusted publisher can be filled in from a run rather than guessed. |
| Publish to npmjs (`external`) | Checks that npm is 11.5.1 or newer (raising it if not), warns about `repository.url`, then `npm publish <tarball>` three times at most. No credential is passed in. |
| Say what the calling workflow still has to do (`publish`) | When `nuget` is on: writes the job the caller must add into the run summary, because this workflow packs those packages and cannot push them. |
| NuGet login, Push the packages (`push-nuget`, in the calling workflow) | Downloads the `publish-packages` artifact, exchanges the job's identity for a key valid for one hour and one use, then `dotnet nuget push --skip-duplicate`, three attempts each. |
| Send Feishu notification (`notify`) | For a release (`0.3.0`) and a base release (`0.3.0-base`); never for a variant. Only when the jobs above came out green — which, with `nuget` on, is before the caller's push has run. |

Each `publish` step is gated on its own channel flag from the resolver; the
`external` steps are gated on the flags the `publish` job reports, and the caller's
`push-nuget` job on `outputs.nuget`. A channel that is off runs nothing at all — a
NuGet-only release never sets up Node.

## Running a release twice

A release can be run more than once — the workflow is re-run from the UI, or the
event is re-triggered — and it has to be safe, because the second run checks out the
same pre-bump commit while the branch and the registries have already moved on.

- **The version commit is skipped** when the target branch already carries that
  version. Committing the bump again would have to rebase onto the branch, where the
  rebuilt assembly is a *binary both sides changed*, and no rebase can resolve that;
  the version is where it belongs, so there is nothing to push.
- **A version the registry already has is not a failure.** npm answers
  `E409 cannot publish over the previously published version`; the retry loop sees it,
  reports it, and moves on, because that is precisely the state the run wanted.
- **A re-run replaces the previous attempt's artifacts.** If the first attempt
  uploaded `publish-packages` and the second failed before it did, the artifact is
  gone — GitHub keeps the latest attempt's. The tarball can always be rebuilt from the
  release tag, which is where the packaging ended up:

  ```bash
  bash publish/changefoldername.sh        # CI_PROJECT_DIR=<checkout>/Unity
  bash publish/package_preprocess.sh      # CI_COMMIT_TAG=<tag>, in the package dir
  cp README.md Unity/README.md            # what the publish copies in
  (cd Unity && npm pack)
  ```

## Inputs

| Input | Default | Description |
| --- | --- | --- |
| `channels` | `peronpm` | Comma-separated list of `peronpm`, `npmjs`, `nuget`. |
| `nuget-project` | the only packable project | The `.csproj` or `.sln` the `nuget` channel packs, relative to the **repository root**. Leave it empty and it is found: the one project without `IsPackable=false`, or the solution holding them when there is more than one. |
| `unity-plugin-project` | — | The `.csproj` or `.sln` whose build produces the assembly the Unity package ships, relative to the **repository root**. When set, it is rebuilt after the version bump and the refreshed files under `working-directory` join the version commit. Leave it empty for a package that ships no precompiled assembly. |
| `unity-plugin-configuration` | `Unity` | The build configuration whose target copies the assembly into the package. Only used with `unity-plugin-project`. |
| `expected-package-prefix` | `com.prpr` | Package name prefix the manifest is moved under. |
| `node-version` | `20` | Node.js used to pack and publish to PeroNPM. The npmjs job pins its own, because trusted publishing needs a newer npm. |
| `working-directory` | the package's own directory | Where the package is, relative to the repository root. Leave it empty and it is found: the shallowest directory whose `package.json` has a name, so a sample project nested deeper cannot be mistaken for the package. |

| Secret | Required | Description |
| --- | --- | --- |
| `APP_ID`, `APP_PK` | yes | The `PeroToolsBot` GitHub App, used for the token that clones this repository and pushes the version commit. |
| `FEISHU_WEBHOOK`, `FEISHU_SECRET` | yes | The notification for releases (a version with no suffix). |
| `NPM_URL` | only for `peronpm` | The PeroNPM registry URL. |
| `NPMJS_BOOTSTRAP_TOKEN` | no | A granular npm token, used only to create a package that does not exist on npmjs yet. Delete it after that release. |

The `.github/actions/publish-nuget` action takes what the caller's job needs, and
nothing this workflow does: `user` (required — the nuget.org profile, `Peropero` in
these repositories), `source` (`https://api.nuget.org/v3/index.json`) and
`artifact-name` (`publish-packages`); `package-path` pushes a directory of packages
instead of the artifact.

There is no `NPMJS_TOKEN` and no `NUGET_API_KEY`: both registries are authenticated
with the job's own OIDC identity, which cannot leak and needs no rotation. The key
nuget.org hands the caller's job is used and gone when that job ends.

## Notes that save an afternoon

- **Provenance comes for free, except it does not, here.** A trusted publish from
  GitHub Actions attaches a provenance attestation automatically — but only for a
  public repository. These package repositories are private, so npmjs gets the
  package without the badge; nothing has to be configured either way, and
  `--provenance` is deliberately not passed (on a private repository it fails).
- **A private repository's first nuget.org policy is provisional.** nuget.org keeps
  a new policy "temporarily active" for seven days and locks it to the repository's
  immutable ids only after a successful publish; if none happens in that window it
  goes inactive until a publish restarts it.
- **The NuGet key expires in an hour and works once**, which is why `NuGet/login`
  and the push are consecutive steps of the same action rather than the top and the
  bottom of a job.
- **`--skip-duplicate` makes a re-run safe.** Re-running a release whose NuGet
  package is already in the feed succeeds instead of failing on the version that
  exists; the npm publish still fails on an already-published version.
- **An empty pack is a failure.** `dotnet pack` on a project with
  `IsPackable=false` — a test project, usually — produces nothing, and a step that
  pushes nothing must not report success.
- **A scoped npmjs name has to be public.** Unscoped names like `com.prpr.accessking`
  publish publicly by default; a `@scope/name` would need `--access public`, which
  the publish does not pass — these packages are unscoped.
- **The first publish needs the package to exist**, which is the manual step
  described above; it cannot be automated away without a token, and tokens are the
  thing being retired.
