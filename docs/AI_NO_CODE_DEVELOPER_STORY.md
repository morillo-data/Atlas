# How a non-developer built ATLAS with AI

This document is the longer version of what's in the README's "About" section. If you're a non-developer with a real problem in your domain, this might be useful as a method, not just a story.

## The starting position

I am not a software developer. My background is in finance and operations. I work at a bank in the Dominican Republic. Before ATLAS, the most "code" I had written was a few macros in Excel and a handful of formulas in Google Sheets. I had never:

- Written a Python program longer than 20 lines.
- Deployed anything to a cloud provider.
- Used `git` from the command line.
- Configured a service account.
- Read a stack trace I didn't immediately panic about.

What I had:

- Six months of frustration with every personal finance product I had tried.
- A *very* clear specification of what the system needed to do, because I had spent years maintaining the previous version of it by hand in spreadsheets.
- A strong domain model — I knew exactly how a credit card's minimum payment is calculated, why a payroll-deducted loan shouldn't appear as a cash outflow, what the difference is between a contractual due date and a current payment due date.
- A few hours per evening, and weekends.

## The method

The pattern was: **I described the problem in plain language, Claude proposed an architecture, I pushed back with constraints from the real world, Claude revised, I deployed and reported.** Over six months and ~200 sessions, that loop produced ATLAS.

What made it work was a hard separation of roles:

| What Claude did | What I did |
|---|---|
| Wrote the code | Defined the problem |
| Proposed the architecture | Pushed back when the architecture was wrong |
| Drafted the tests | Validated against real money |
| Diagnosed bugs | Reported what I was seeing |
| Suggested patterns | Decided which patterns to adopt |
| Generated the verification scripts | Ran every deploy |

The crucial sentence in that table is "decided which patterns to adopt." I never delegated decisions. Claude is excellent at proposing options and surfacing trade-offs. It is not good at knowing which trade-off matters for *my* household with *my* constraints. That's my job.

## The constitution

A six-month project run by a non-developer with an AI as pair-programmer has a specific failure mode: **the AI forgets**. Each session starts fresh. Without a way to carry state between sessions, the AI re-proposes patterns it already proposed, re-introduces bugs it already fixed, contradicts decisions it already endorsed.

The solution was to formalize a "constitution" — a set of documents that every new session must read before doing anything else. It contains:

- **Identity and mission** — what the system is, what the modes are, what the rules of engagement are between me and the AI.
- **State summary** — current financial position, current debt structure, current code state.
- **Rules (R1-R25)** — invariants. "Never write column W for a `deuda_estado_cuenta` action" is R23. "Bank balances are authoritative over derived formulas" is R22. These are hard-won.
- **Lessons (L1-L260+)** — specific decisions, with the context that produced them. "L231: a generic statement-update function silently corrupted fixed-installment loans" is the seed of ADR-004 in this repository.
- **Pending decisions and roadmap** — what's open, what's blocked, what's next.

Every new session of the AI reads the constitution before doing any work. This is what keeps a 6-month project coherent. Without it, ATLAS would be 6 different systems stitched together by the same name.

## The trade-offs of this method

### What works

- **Speed of iteration is extraordinary.** A pattern is proposed, debated, prototyped, and tested in a single evening. A traditional developer at my level of experience would have needed weeks for the same loop.
- **The architectural quality is higher than I could produce alone.** I would have written this as one big script with everything inlined. The dispatcher pattern (ADR-001), the verify-on-use discipline (ADR-002), the type-aware allow-set (ADR-004) — these are patterns I would not have invented. But once they were proposed, I could evaluate them on their merits because I understood my domain.
- **Documentation is a side effect.** Because every session is text, the project has an audit trail of decisions that a normal codebase doesn't have. The ADRs in this repository are distilled from session transcripts.

### What doesn't

- **The AI makes confident mistakes.** Many of them. The discipline of always reading code, always reading test output, always validating against the live Sheet has caught hundreds of small errors. I never accept "trust me, this should work" from the AI.
- **It's tempting to over-build.** The AI is happy to propose elaborate solutions to simple problems. The discipline of "what's the minimum that solves my actual problem?" has to come from me.
- **Skills don't compound the way they would with a human teacher.** I have written and shipped 30,000+ lines of Python in this project. I still couldn't pass a Python coding interview. The knowledge I have is operational, not theoretical.

## What I would tell someone in my position

1. **Pick a problem you genuinely have**, not one that sounds like a good portfolio piece. The motivation has to outlast the bugs.

2. **Be the senior on the team.** The AI is the junior. You bring the domain knowledge, the validation, and the judgment about which trade-offs matter. The AI brings the code.

3. **Write the constitution early.** Even if it's just a single markdown file with "here's what this is and how it works." Read it at the start of every session. Update it when decisions change.

4. **Treat tests as load-bearing.** You can't read every line of code the AI generates. You can read the test output. Every new behavior gets a test. Every bug fix gets a regression test.

5. **Validate against the real thing.** I never trusted a financial calculation until I had checked it against the actual balance in the actual bank. The AI proposes; the real world disposes.

6. **Document the lessons.** When something breaks in a way the AI should have caught but didn't, write down what you learned and add it to the constitution. The AI's next session will be smarter for it.

7. **Don't pretend you're a developer.** I am very explicit, in every session, that I am a finance person. The AI calibrates its explanations accordingly, and I don't waste effort trying to look like something I'm not.

## What this means for software

I think we are in the early hours of a real shift. The people who know domains — finance, healthcare, logistics, education, agriculture — and who have been waiting for a developer to build the tool that doesn't exist in their domain, are about to discover they can build the tool themselves.

The result will not be code that passes a senior-engineer review on style alone. But it will be code that **solves the problem** — and the problem is the part that traditional software has always struggled with, because the gap between "I understand the domain" and "I can write the code" was structural.

ATLAS is one data point. Two adults, eighteen debts, six months. The next data point is yours.

---

*If you found this useful, the code in this repository is MIT licensed. The constitution pattern, the role separation, and the validation discipline are also free to copy — though those are more philosophy than software.*
