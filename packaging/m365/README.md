# GetWhys for Microsoft 365 Copilot

The source of the **GetWhys** app on Microsoft Marketplace
([WA200012755](https://marketplace.microsoft.com/en-us/product/wa200012755)),
named "GetWhys MCP" until 1.7.4. `scripts/package-m365-app.sh` builds
`dist/getwhys-m365.zip`, which is uploaded to Partner Center after a release.
The store listing's text and screenshots are in [`listing/`](listing/README.md).

## What's in the package

```text
manifest.json (app manifest 1.31, id 87b884ad-6fa6-44b7-ab76-d3af04ac30b3)
├── agentConnectors → the GetWhys connector
│   └── remoteMcpServer https://api.getwhys.io/mcp/org (ConnectionVault)
├── copilotAgents.declarativeAgents → declarativeAgent.json (v1.9): the GetWhys agent
│   ├── actions → ai-plugin.json (v2.4): RemoteMCPServer, same endpoint (OAuthPluginVault)
│   └── agent_skills → skills/validate-gtm-output
└── agentSkills → skills/<name>/ (one per skills/ folder, added by the build)
```

Until 1.7.4 the agent was built as a separate app, "GetWhys Buyer
Intelligence". Microsoft's store guidelines don't allow two listings for one
product, so it moved into this app. The app, the agent and the connector are all
named "GetWhys" because Copilot shows the app's name on the agent's page and on
the Plugins page.

Both tool sources discover the MCP server's tools at runtime, so neither lists
them. The skill files are copied from `skills/` at build time; the build fails
if they differ.

## Two sign-ins

The connector and the agent each sign users in to GetWhys separately, through
sign-ins that Microsoft stores. The manifests hold only their IDs, never a
client ID, secret or token.

- **Connector:** `manifest.json` `agentConnectors[].…authorization`, type
  `ConnectionVault` with `referenceId` `shared_getwhysmcp`, the ID of GetWhys's
  Power Platform connector, "GetWhys MCP". Copilot Studio signs in through the
  same Power Platform connector, which registers its own OAuth client with
  GetWhys. Users connect the app's connector on Copilot's Plugins page (or
  Settings → Sources). The build fails if the app's connector names any other
  sign-in.
- **Agent:** `ai-plugin.json` `runtimes[].auth.reference_id`, type
  `OAuthPluginVault`. It's the configuration Agents Toolkit's `dcr/register` made
  for the former agent app on 2026-11-20, with `applicableToApps: AnyApp` and
  `targetAudience: AnyTenant`, so it works in this app too. Microsoft can't
  delete such a configuration. The agent asks users to sign in on their first
  GetWhys tool call.

The build fails if the two IDs are equal, or if a manifest holds credentials.

## Build and check

```bash
./scripts/package-m365-app.sh                 # version from .claude-plugin/plugin.json
VERSION=v0.7.4 ./scripts/package-m365-app.sh  # the version a v0.7.4 tag would ship (1.7.4)
./scripts/check-mcp-oauth.sh                  # the live sign-in metadata (releases run it)
```

`package-m365-app.sh` checks the listing, the manifests' store rules (publisher
name, "Microsoft Copilot" at first mention, sign-up, get-started, contact and
help links), the connector's and the agent's settings, Microsoft's JSON schemas,
and the package's skill rules.

Microsoft's own package validation needs a Microsoft 365 sign-in (Agents Toolkit
CLI, `atk auth login m365`). It passed 60 rules for 1.7.5 on 2026-12-18:

```bash
atk validate --package-file dist/getwhys-m365.zip -i false
```

## Test a change in our tenant

The live app is installed in our tenant, so test a copy with its own app ID.
Verified 2026-12-10:

1. Unzip `dist/getwhys-m365.zip`, give `manifest.json` a new `id` (any GUID),
   and zip the files again at the root.
2. `atk install --file-path <zip> -i false` installs it for you and prints a
   `TitleId`. Copilot takes a minute or two to show it.
3. The agent is at `https://copilot.cloud.microsoft/chat/agent/<TitleId>.getwhysBuyerIntelligence`.
   Its first GetWhys tool call shows **Sign in to GetWhys**. Each tool call
   then asks you to **Confirm**, and one prompt asks to **Allow** GetWhys for
   future requests.
4. On **Plugins**, the copy lists its connection and its skill. Turn the copy on
   with its switch before **Connect** works.
5. `atk uninstall -i false --mode title-id --title-id <TitleId>` removes it.

Microsoft stores each sign-in per app and user, so a fresh copy asks again. The
GetWhys sign-in reuses the browser's GetWhys session. To sign in as another
GetWhys user, use a fresh copy in a browser window with no GetWhys cookies, and
type that user's email and password rather than using a single sign-on button.

The first research call in a new conversation sometimes fails with "the
research request failed" while GetWhys logs no error; asking again usually
works.

## Customer installation and sign-in

1. An administrator acquires **GetWhys** from Microsoft Marketplace, allows the
   publisher and the app in the Microsoft 365 admin center, and makes it
   available to users with Microsoft 365 Copilot.
2. A user opens the **GetWhys** agent from their agents and starts from a
   conversation starter, or connects GetWhys on Copilot's Plugins page to use
   it in Copilot Chat and Cowork.
3. On the first GetWhys tool call (or **Connect**), the user signs in to GetWhys
   with an account in the GetWhys organization whose personas, frameworks and
   documents they want, and allows access.

GetWhys decides organization access from the signed-in user, not from the
Microsoft tenant. A user removes access by signing out of the agent, or
disconnecting the connection, in Copilot's settings; an administrator can
unassign or remove the app. Nobody creates an agent, attaches a tool, registers
an OAuth client or enters a secret.
