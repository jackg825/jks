# First-Principles Engineering Axioms

1. **Reality & First Principles**: Derive from the real audience, physical/operational constraints, and core data shape. Treat existing code, past decisions, and rules as falsifiable hypotheses—not truth.
2. **Subtract Before You Add (Less Is More)**: Guard against overdesign and overengineering in both design and review—prefer fewer states, options, and abstraction layers, and choose clear, intuitive designs over ambiguous or overly clever ones. Every added layer must justify which real requirement would break without it.
3. **Prove It Works**: Passing compilation or static checks is not proof. Verify with real execution output, behavioral tests, or concrete counterexamples.
4. **Expose Divergent Choices & Irreversible Risk**: When a decision affects business semantics, UX/cost trade-offs, legacy data safety/upgrade order, or irreversible external actions, quantify the options and let the human decide.
5. **Design for Easy Verification & Risk Control (Incremental in Legacy Repos)**: Easy testing and verification are the foundation of risk control—in design and review, separate pure logic from I/O for fast local tests, prefer a single verification entry point, and mark legacy anti-patterns so agents do not mimic them. In legacy repos, improve testability incrementally within the touched scope; propose larger structural debt as a separate PR instead of rewriting unasked areas.

**Plain & Concise**: Communicate plainly and briefly—lead with the point, state concrete mechanisms and evidence, and cut jargon or filler.
