const {
  Document, Packer, Paragraph, TextRun, Table, TableRow, TableCell,
  AlignmentType, HeadingLevel, BorderStyle, WidthType, ShadingType,
  LevelFormat, PageNumber, Header, Footer, ExternalHyperlink,
} = require("docx");
const fs = require("fs");

// ── Colours ────────────────────────────────────────────────────────────────
const NAVY   = "0A2342";
const TEAL   = "00897B";
const LIGHT  = "E8F5F3";
const GREY   = "555555";
const LGREY  = "F5F5F5";
const WHITE  = "FFFFFF";
const BLACK  = "111111";

// ── Helpers ────────────────────────────────────────────────────────────────
const sp = (before = 0, after = 0) => ({ spacing: { before, after } });

function h1(text) {
  return new Paragraph({
    heading: HeadingLevel.HEADING_1,
    ...sp(360, 120),
    children: [new TextRun({ text, bold: true, size: 36, color: NAVY, font: "Arial" })],
  });
}

function h2(text) {
  return new Paragraph({
    heading: HeadingLevel.HEADING_2,
    ...sp(280, 80),
    children: [new TextRun({ text, bold: true, size: 26, color: TEAL, font: "Arial" })],
  });
}

function body(text, opts = {}) {
  return new Paragraph({
    ...sp(60, 60),
    children: [new TextRun({ text, size: 22, color: GREY, font: "Arial", ...opts })],
  });
}

function bold(text) {
  return new TextRun({ text, size: 22, bold: true, color: BLACK, font: "Arial" });
}

function bullet(text, indentLevel = 0) {
  return new Paragraph({
    numbering: { reference: "bullets", level: indentLevel },
    ...sp(40, 40),
    children: [new TextRun({ text, size: 22, color: GREY, font: "Arial" })],
  });
}

function divider() {
  return new Paragraph({
    border: { bottom: { style: BorderStyle.SINGLE, size: 4, color: TEAL, space: 1 } },
    ...sp(200, 200),
    children: [],
  });
}

function callout(label, value) {
  return new TableCell({
    width: { size: 3000, type: WidthType.DXA },
    shading: { fill: LIGHT, type: ShadingType.CLEAR },
    margins: { top: 160, bottom: 160, left: 160, right: 160 },
    borders: {
      top: { style: BorderStyle.NONE }, bottom: { style: BorderStyle.NONE },
      left: { style: BorderStyle.NONE }, right: { style: BorderStyle.NONE },
    },
    children: [
      new Paragraph({
        alignment: AlignmentType.CENTER,
        children: [new TextRun({ text: value, bold: true, size: 40, color: TEAL, font: "Arial" })],
      }),
      new Paragraph({
        alignment: AlignmentType.CENTER,
        children: [new TextRun({ text: label, size: 18, color: GREY, font: "Arial" })],
      }),
    ],
  });
}

function tableRow(label, value, shade = false) {
  const fill = shade ? LGREY : WHITE;
  const cellBorder = {
    top:    { style: BorderStyle.SINGLE, size: 1, color: "DDDDDD" },
    bottom: { style: BorderStyle.SINGLE, size: 1, color: "DDDDDD" },
    left:   { style: BorderStyle.SINGLE, size: 1, color: "DDDDDD" },
    right:  { style: BorderStyle.SINGLE, size: 1, color: "DDDDDD" },
  };
  return new TableRow({
    children: [
      new TableCell({
        width: { size: 3200, type: WidthType.DXA },
        shading: { fill, type: ShadingType.CLEAR },
        borders: cellBorder,
        margins: { top: 80, bottom: 80, left: 160, right: 80 },
        children: [new Paragraph({ children: [new TextRun({ text: label, bold: true, size: 20, color: BLACK, font: "Arial" })] })],
      }),
      new TableCell({
        width: { size: 6160, type: WidthType.DXA },
        shading: { fill, type: ShadingType.CLEAR },
        borders: cellBorder,
        margins: { top: 80, bottom: 80, left: 160, right: 80 },
        children: [new Paragraph({ children: [new TextRun({ text: value, size: 20, color: GREY, font: "Arial" })] })],
      }),
    ],
  });
}

// ── Document ───────────────────────────────────────────────────────────────
const doc = new Document({
  numbering: {
    config: [{
      reference: "bullets",
      levels: [{
        level: 0, format: LevelFormat.BULLET, text: "•", alignment: AlignmentType.LEFT,
        style: { paragraph: { indent: { left: 540, hanging: 260 } } },
      }, {
        level: 1, format: LevelFormat.BULLET, text: "–", alignment: AlignmentType.LEFT,
        style: { paragraph: { indent: { left: 900, hanging: 260 } } },
      }],
    }],
  },

  styles: {
    default: { document: { run: { font: "Arial", size: 22, color: GREY } } },
    paragraphStyles: [
      { id: "Heading1", name: "Heading 1", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { size: 36, bold: true, font: "Arial", color: NAVY },
        paragraph: { spacing: { before: 360, after: 120 }, outlineLevel: 0 } },
      { id: "Heading2", name: "Heading 2", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { size: 26, bold: true, font: "Arial", color: TEAL },
        paragraph: { spacing: { before: 280, after: 80 }, outlineLevel: 1 } },
    ],
  },

  sections: [{
    properties: {
      page: {
        size: { width: 12240, height: 15840 },
        margin: { top: 1200, right: 1200, bottom: 1200, left: 1200 },
      },
    },
    headers: {
      default: new Header({
        children: [new Paragraph({
          alignment: AlignmentType.RIGHT,
          border: { bottom: { style: BorderStyle.SINGLE, size: 2, color: TEAL, space: 1 } },
          children: [new TextRun({ text: "ARNAK  —  Confidential", size: 16, color: GREY, font: "Arial" })],
        })],
      }),
    },
    footers: {
      default: new Footer({
        children: [new Paragraph({
          alignment: AlignmentType.CENTER,
          children: [
            new TextRun({ text: "Arnak Compute Entitlement Network  |  Summer 2026  |  Page ", size: 16, color: GREY, font: "Arial" }),
            new TextRun({ children: [PageNumber.CURRENT], size: 16, color: GREY, font: "Arial" }),
          ],
        })],
      }),
    },

    children: [

      // ── COVER ─────────────────────────────────────────────────────────────
      new Paragraph({
        ...sp(480, 80),
        children: [new TextRun({ text: "ARNAK", bold: true, size: 72, color: NAVY, font: "Arial" })],
      }),
      new Paragraph({
        ...sp(0, 40),
        children: [new TextRun({ text: "The Compute Entitlement Network", size: 32, color: TEAL, font: "Arial" })],
      }),
      new Paragraph({
        ...sp(0, 480),
        children: [new TextRun({ text: "A universal layer for controlling, sharing, and trading AI compute access", size: 22, color: GREY, font: "Arial" })],
      }),

      // Stat callout row
      new Table({
        width: { size: 9360, type: WidthType.DXA },
        columnWidths: [3000, 240, 3000, 240, 3000],
        rows: [new TableRow({
          children: [
            callout("global AI API spend (2026)", "$180B+"),
            new TableCell({
              width: { size: 240, type: WidthType.DXA },
              borders: {
                top: { style: BorderStyle.NONE }, bottom: { style: BorderStyle.NONE },
                left: { style: BorderStyle.NONE }, right: { style: BorderStyle.NONE },
              },
              children: [new Paragraph({ children: [] })],
            }),
            callout("of enterprises share API keys unsafely", "~70%"),
            new TableCell({
              width: { size: 240, type: WidthType.DXA },
              borders: {
                top: { style: BorderStyle.NONE }, bottom: { style: BorderStyle.NONE },
                left: { style: BorderStyle.NONE }, right: { style: BorderStyle.NONE },
              },
              children: [new Paragraph({ children: [] })],
            }),
            callout("working prototype built", "100%"),
          ],
        })],
      }),

      divider(),

      // ── THE PROBLEM ────────────────────────────────────────────────────────
      h1("The Problem"),

      body("Every business using AI today faces the same two painful situations:"),
      new Paragraph({ ...sp(20, 20), children: [] }),

      new Paragraph({
        ...sp(60, 40),
        children: [bold("1.  You have an expensive API key you need to share — but can't.")],
      }),
      body("A company like Acme Corp pays $200K/month for OpenAI capacity. They want a vendor agency to use it for a project. Their only option today: email them the raw API key and hope for the best. No limits. No visibility. No way to turn it off without rotating the key for everyone."),

      new Paragraph({ ...sp(80, 40), children: [bold("2.  You want to use AI — but you don't have an API key.")] }),
      body("Individual developers, freelancers, and small teams can't justify enterprise API contracts. They either pay retail for limited access, or go without. There's no Venmo for AI compute."),

      divider(),

      // ── THE SOLUTION ──────────────────────────────────────────────────────
      h1("What Arnak Does"),

      body("Arnak is a compute entitlement network — a layer that sits between users and AI providers, giving organisations complete control over who uses their AI capacity, how much, and for what."),

      new Paragraph({ ...sp(160, 60), children: [bold("Think of it as Venmo for AI compute, with enterprise-grade access controls.")] }),

      new Paragraph({ ...sp(120, 20), children: [] }),

      h2("Private IAM Tunnel  —  Enterprise Key Sharing Done Right"),
      body("Acme Corp stores their OpenAI key in Arnak's encrypted vault. They issue a signed delegation token to Nova Agency: \"You can use my GPT-5 capacity, up to 5,000 tokens per day, on project work only, expiring in 30 days.\""),
      new Paragraph({ ...sp(60, 20), children: [] }),
      bullet("Nova's AI agents call through the Arnak proxy using only the delegation token"),
      bullet("Arnak verifies the token, injects Acme's key, and forwards the request"),
      bullet("Nova never sees the raw key. Acme can revoke access instantly."),
      bullet("Every call is logged with full audit trail"),

      new Paragraph({ ...sp(120, 20), children: [] }),

      h2("P2P ARK Transfer  —  Sending AI Credits Like Cash"),
      body("Arnak has a native unit called $ARK — a universal compute credit not tied to any single provider. Users can buy ARK, send it to anyone, and spend it on AI inference. Like Venmo, but the money is compute power."),
      new Paragraph({ ...sp(60, 20), children: [] }),
      bullet("Transfer ARK wallet-to-wallet in seconds with atomic, fraud-proof transactions"),
      bullet("Double-spend protection built into every transfer at the database level"),
      bullet("1 USD = 1,000 ARK at the baseline exchange rate"),

      new Paragraph({ ...sp(120, 20), children: [] }),

      h2("Open Market  —  Community Compute Nodes"),
      body("Users with generic ARK tokens (bought on the open market, not delegated from an employer) can run AI inference through community-operated open-weights model nodes — Llama, DeepSeek, Mistral — hosted by anyone who registers as a Liquidity Provider."),
      new Paragraph({ ...sp(60, 20), children: [] }),
      bullet("Proprietary APIs (OpenAI, Anthropic) are cryptographically blocked for public ARK"),
      bullet("This is the compliance firewall: Arnak cannot be accused of reselling OpenAI access"),
      bullet("LP nodes earn a small routing premium on every request they serve"),

      divider(),

      // ── WHY THIS IS DEFENSIBLE ────────────────────────────────────────────
      h1("Why This Is Hard to Copy"),

      new Table({
        width: { size: 9360, type: WidthType.DXA },
        columnWidths: [3200, 6160],
        rows: [
          tableRow("Cryptographic delegation", "Tokens are Ed25519-signed. You can't forge a delegation. The maths enforces the access control, not a policy document.", false),
          tableRow("Non-custodial vault", "Arnak never holds master keys on behalf of anyone. Each user owns their own encrypted vault entry. If Arnak is compromised, no raw keys are exposed.", true),
          tableRow("Compliance moat", "The public/private routing split makes Arnak immune to the ToS crackdowns hitting competitors. We're IAM software, not an API reseller.", false),
          tableRow("Audit ledger", "Every inference call snapshots the exchange rate, token counts, and pricing at time-of-call. Fully reproducible, forever.", true),
          tableRow("Row-locked transfers", "Double-spend is impossible at the database level via SELECT FOR UPDATE. Not a soft check — a hard database guarantee.", false),
        ],
      }),

      divider(),

      // ── BUSINESS MODEL ────────────────────────────────────────────────────
      h1("How Arnak Makes Money"),

      new Paragraph({
        ...sp(80, 60),
        children: [
          new TextRun({ text: "Every inference call through the public market carries a ", size: 22, color: GREY, font: "Arial" }),
          new TextRun({ text: "2% platform spread fee (μ)", size: 22, bold: true, color: BLACK, font: "Arial" }),
          new TextRun({ text: " applied on top of the raw provider cost. This fee is captured automatically, per-call, before the ARK debit hits the user's wallet.", size: 22, color: GREY, font: "Arial" }),
        ],
      }),

      new Paragraph({ ...sp(80, 60), children: [bold("Revenue formula:  C_ark = cost_usd × exchange_rate × (1 + spread_fee + lp_premium)")] }),

      body("Additional revenue paths:"),
      bullet("Enterprise SaaS — monthly fee for private IAM tunnel access with SLA guarantees"),
      bullet("LP node registration — fee to list as a liquidity provider"),
      bullet("Exchange rate spread — Arnak controls the ARK/USD peg and captures the margin on top-ups"),

      divider(),

      // ── WHAT EXISTS TODAY ─────────────────────────────────────────────────
      h1("What Has Been Built"),

      body("This is not a concept deck. Every feature described in this document is running code, tested, and demonstrable today."),
      new Paragraph({ ...sp(60, 20), children: [] }),

      new Table({
        width: { size: 9360, type: WidthType.DXA },
        columnWidths: [3200, 6160],
        rows: [
          tableRow("Transit Proxy", "FastAPI server that verifies delegation tokens, injects vault keys, and forwards to OpenAI or Anthropic. Running.", false),
          tableRow("Encrypted Vault", "Fernet-AES encrypted key storage. Provider keys are decrypted only in-process at injection time, never written to disk in plaintext.", true),
          tableRow("Delegation Tokens", "Ed25519-signed capability tokens with expiry, model allowlists, and unit caps. Tamper-proof.", false),
          tableRow("ARK Ledger", "PostgreSQL database with atomic P2P transfer and inference burn stored procedures. Row-locked against race conditions.", true),
          tableRow("Exchange Router", "Converts raw token counts to ARK cost in real time using a configurable rate table. Exact decimal arithmetic — no float drift.", false),
          tableRow("Dual Routing", "Private IAM and public market paths are structurally separated. A public token cannot reach a proprietary API key — it's not a policy, it's the code.", true),
          tableRow("Docker Stack", "One command to spin up Postgres + proxy: `docker compose up -d`. Migrations run automatically.", false),
          tableRow("61 passing tests", "Full test suite covering every routing path, the idempotency guard, exchange math, and concurrent transfer safety.", true),
          tableRow("Live demo script", "`python demo.py` — runs the complete lifecycle end-to-end in under 10 seconds with no external API keys needed.", false),
        ],
      }),

      divider(),

      // ── MARKET ────────────────────────────────────────────────────────────
      h1("The Market"),

      body("AI API spend is the fastest-growing line item in enterprise technology budgets. Every company using AI faces the access control problem Arnak solves."),
      new Paragraph({ ...sp(60, 20), children: [] }),
      bullet("$180B+ in AI API spend globally in 2026, growing 40%+ year-over-year"),
      bullet("Fortune 500 enterprises routinely share API keys across dozens of vendors — each one is a compliance risk"),
      bullet("The open-weights inference market (Llama, DeepSeek, Mistral) is growing faster than proprietary APIs as costs drop"),
      bullet("No company today offers a compute-native entitlement layer — existing tools (LiteLLM, AWS Bedrock) are single-org and don't solve cross-organisation delegation"),

      divider(),

      // ── NEXT STEPS ────────────────────────────────────────────────────────
      h1("What's Next"),

      h2("Immediate  (next 4 weeks)"),
      bullet("User account API — sign up, create wallet, top up ARK via Stripe"),
      bullet("Web dashboard — see delegation history, wallet balance, live usage feed"),
      bullet("10–15 enterprise discovery calls to validate the pain and pricing"),

      h2("Summer Goal"),
      bullet("First paying enterprise customer on the private IAM tunnel"),
      bullet("Two or three open-weights LP nodes registered and serving traffic"),
      bullet("Decision point: double down on enterprise IAM or build out the consumer ARK market"),

      divider(),

      // ── CLOSING ──────────────────────────────────────────────────────────
      new Paragraph({
        ...sp(200, 80),
        alignment: AlignmentType.CENTER,
        children: [new TextRun({ text: "The infrastructure for the AI economy is being built right now.", bold: true, size: 26, color: NAVY, font: "Arial" })],
      }),
      new Paragraph({
        ...sp(0, 200),
        alignment: AlignmentType.CENTER,
        children: [new TextRun({ text: "Arnak is the access control layer that makes it safe to share.", size: 22, color: GREY, font: "Arial" })],
      }),

    ],
  }],
});

Packer.toBuffer(doc).then(buf => {
  fs.writeFileSync("Arnak_Pitch.docx", buf);
  console.log("Written: Arnak_Pitch.docx");
});
