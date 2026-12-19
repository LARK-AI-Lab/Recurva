---
orphan: true
order: 1
category: Research
chart: nested-loops
summary: Most self-improving agents leave recursion implicit, conflating task gains with genuine meta-level progress. Recurva is an open-source infrastructure built on an algorithm-independent nested-loops protocol and sealed X/Y evaluation to make RSI explicit, attributable, and debuggable.
---

# First Blog of Recurva: Making Recursion Explicit

> Rejecting "Pseudo-Recursive Self-Improvement"

Over the past year or two, agent self-improvement has produced a wave of active work: an agent system can iteratively rewrite prompts, adjust workflows, or even refactor its entire agent harness in response to feedback, steadily climbing benchmark scores. Another line of work explores self-rewarding, self-critique, self-play, and automated training loops that improve agents by updating model weights. Across these efforts, observing a gain on a concrete target metric is often taken as sufficient evidence that an algorithm works.

Yet the moment we speak of **Recursive Self-Improvement (RSI)**, a fundamental methodological gap emerges. Ordinary self-improvement asks only that *task performance gets better*; RSI genuinely promises that **the mechanism producing those improvements gets better over time**. In most existing approaches, however, this "recursion" remains implicit—neither guaranteed by the algorithm's structure nor directly observable and attributable during an experiment. Over time, the definition of RSI becomes diluted, and the defining recursive advantage that separates it from standard self-improvement fades out of view.

To address this, we designed and open-sourced **Recurva**—a dedicated infrastructure for designing, executing, debugging, and auditing RSI algorithms. Unlike approaches that leave recursion implicit inside a single algorithm, Recurva introduces an algorithm-independent **nested-loops** protocol and a controlled runtime that turn recursion itself into a first-class, explicitly engineered, and independently evaluable object. In this post, we walk through Recurva's core protocol, its runtime architecture, and our empirical study and algorithmic diagnosis across three contrasting benchmarks.

---

## 1. From Implicit Recursion to Three Core Methodological Challenges

Consider an AI system $\Phi_\theta$ parameterized by a mutable state $\theta$ (where $\theta$ need not be model weights—it may represent prompts, a skill library, helper scripts, or an entire agent harness) together with an optimization objective $J(\theta)$. An improvement procedure $f$ repeatedly updates the state, producing an observable trajectory:

$$\theta^{(t+1)} = f(\theta^{(t)}, J)$$

Standard self-improvement requires only a positive net gain—the cumulative sum of single-step improvements $\Delta J^{(t)} = J(\theta^{(t+1)}) - J(\theta^{(t)})$ is positive (smoothly, $\frac{\mathrm{d}J}{\mathrm{d}t} > 0$). Idealized RSI makes a stronger demand: improvements should enable larger subsequent improvements, corresponding to a second-order difference constraint:

$$\Delta J^{(t+1)} - \Delta J^{(t)} > 0 \quad \Longleftrightarrow \quad \frac{\mathrm{d}^2 J}{\mathrm{d}t^2} > 0$$

:::{figure} figures/chart-line.png
:width: 95%
:align: center

**Figure 1.** Comparison of performance trajectories between ordinary self-improvement and recursive self-improvement (RSI).
:::

In practice, pursuing RSI implicitly inside a single loop runs straight into three unavoidable obstacles, risking **pseudo-RSI**:

1. **Inability to distinguish a better system from a better improver.** Rising task scores alone cannot reveal whether gains stem from a fortunate update to the current harness state $\theta$ or from a genuine upgrade to the improvement mechanism $f$ itself.
2. **Difficulty attributing gains.** Along a single trajectory, changes in system state, task difficulty, budget allocation, and diminishing returns under bounded objectives are entangled. An upward curve cannot be attributed directly to recursion; conversely, a stronger improvement mechanism approaching a performance ceiling or facing diminishing returns may not exhibit pointwise acceleration.
3. **Evaluation feedback leakage masking generalization.** When an improvement method searches directly against signals tied to evaluation, apparent gains often reflect local overfitting to the active task—degenerating into **test-time scaling** rather than transferable capability improvement.

Ultimately, studying the **"R"** in RSI cannot rely on passively inspecting second-order curves. It requires turning "improving the improvement mechanism" into an **explicit, controllable, and attributable infrastructure problem**.

---

## 2. Core Protocol: Algorithm-Independent Nested Loops

Recurva makes recursive relationships explicit through a minimal, **algorithm-independent nested-loops protocol**.

Take the simplest two-layer nesting as an example. To explicitly optimize the improvement procedure $f$, we parameterize it by a mutable state $\psi$ as $f_\psi$ (where $\psi$ can likewise be prompts, search strategies, an improver harness, or a cross-task experience library) and introduce an **outer loop** dedicated to updating $\psi$:

- **Inner Loop:** Under a given mechanism $f_\psi$, optimize the system state $\theta$ against the task objective $J$:

  $$\theta^{(t+1)} = f_\psi(\theta^{(t)}, J)$$

- **Outer Loop:** Evaluate a candidate mechanism $\psi$ by **executing the inner loop under identical initial states, tasks, and budgets** to measure its improvement efficacy $\Upsilon(\psi)$ (for example, the gain $\Delta J$ achieved by the inner loop or collected execution feedback), and update $\psi$ via an outer update rule $g$:

  $$\psi^{(s+1)} = g\bigl(\psi^{(s)}, \Upsilon(\psi^{(s)})\bigr)$$

Notice that these two equations are **structurally isomorphic**: whether inner or outer, each layer does the exact same thing—iteratively updating a mutable state according to its own objective and update rule. The two layers differ only in invocation direction (configuring improvement rules inward, aggregating execution evidence outward).

This structure yields two essential properties:

- **Explicit recursive control:** The inner loop targets static task performance $J$, while the outer loop directly targets improvement efficacy $\Upsilon$, turning recursive improvement into a separate objective that can be designed, tuned, and debugged.
- **Decoupling and causal attribution:** Candidate improvement mechanisms $\psi$ can be benchmarked from identical initial states under matched task sequences, evaluators, and compute budgets, isolating the causal contribution of every outer-layer update.

Precisely because of this structural isomorphism, Recurva is not a fixed two-layer (inner/outer loop) algorithm. While several existing algorithms have implemented specific two-loop methods, Recurva abstracts a **general nested protocol composable to arbitrary depth**: any layer can act as an inner loop to the layer above it and as an outer loop to the layer below it. The outer update rule $g$ can itself be parameterized as $g_\omega$ and optimized by a third or deeper layer without introducing a single new protocol abstraction.

:::{figure} figures/protocol.png
:width: 95%
:align: center

**Figure 2.** Illustration of the Nested Loops protocol: self-contained loop layers and cross-layer nesting mechanisms.
:::

The entire protocol distills down to two minimal abstractions:

- **Loop Layer:** A self-contained self-improvement unit encapsulating optimization targets, an improvement method, evaluators, feedback and retention policies, and a resource budget.
- **Nesting Mechanism:** A cross-layer contract specifying which inner layers an outer layer may invoke, which inner targets or parameters it is permitted to override, and which execution outcomes it may observe.

---

## 3. Runtime Architecture: Enforcing Isolation, Budgets, and Auditability

Turning a nested-loops protocol into a reliable engineering system is not about writing nested `for` loops—it is about enforcing **experimental boundaries** across arbitrary nesting depth. Centered on preventing leakage, governing permissions, and guaranteeing auditability, Recurva's runtime provides three foundational safeguards:

### 1. Strict X / Y Dual-Channel Evaluation Isolation

Within every loop layer, Recurva splits evaluation into two strictly separated channels:

- **X (Calibration Feedback):** Delivers metrics, diagnostics, and execution trajectories to the improvement method to drive subsequent candidate proposals.
- **Y (Held-out Evaluation):** **Completely sealed** from the layer's improvement method at runtime (even feedback-dependent stopping conditions obey this visibility boundary) and used exclusively for final candidate retention once a run concludes.

When both channels share the same sandbox or task environment, developers can declare a shared `Executor` that runs each candidate once and supplies the recorded output to both X and Y evaluators—preserving strict isolation without duplicating execution cost.

:::{figure} figures/mermaid-loop-layer-en.png
:width: 95%
:align: center

**Figure 3.** Runtime flow of a Loop Layer, separating the method-visible X feedback path from the sealed Y retention path.
:::

### 2. Declarative Cross-Layer Nesting Boundaries

Whenever an outer layer invokes an inner layer, which inner parameters it may override and which execution outcomes it may observe must be explicitly authorized by a `NestingPolicy`. By default, an inner layer returns only execution status, retained candidates, and resource cost—**inner sealed Y records are never exposed to the outer layer** unless explicitly permitted. Every cross-layer output passes through observation projection before crossing the boundary, ensuring causal attribution rests on clean, enforceable contracts.

:::{figure} figures/mermaid-nesting-en.png
:width: 95%
:align: center

**Figure 4.** Runtime flow of a child-layer invocation and cross-layer observation projection.
:::

### 3. Auditability, Recovery, and Budget Control for Expensive Nested Runs

Nested RSI experiments are long-running and resource-intensive, so Recurva builds three infrastructure primitives into its core runtime:

- **Auditability:** Every candidate modification is stored as an immutable snapshot, and every runtime action is recorded in an append-only event log (`events.jsonl`), allowing full post-hoc inspection of the entire execution tree.
- **Recovery:** After an interruption or crash, the runtime deterministically reconstructs state by replaying the event log—reusing completed child runs via memoization and resuming interrupted runs from their last committed checkpoint.
- **Cost Control:** Token usage, monetary cost, wall-clock time, and step counts roll up hierarchically to all ancestor layers. When a parent hard budget limit is hit, the corresponding subtree is canceled recursively, guaranteeing fair algorithm comparisons under matched compute budgets.

---

## 4. Empirical Study: Mapping the Operating Boundaries of Harness² with Recurva

To validate Recurva's executability, attribution capabilities, and diagnostic power, we instantiate a concrete two-layer system, **Harness²**, which keeps foundation model weights frozen and optimizes only the surrounding agent harness. Mapped directly onto Recurva's Loop Layer abstractions, its two layers are defined as follows:

| Protocol Element | Loop Layer 1 (Inner: Optimizing the Harness) | Loop Layer 2 (Outer: Evolving the Experience Library) |
| :--- | :--- | :--- |
| **Mutable System State** | $\theta$: The agent harness for the current task (prompts, tool guidance, skills, and scripts; experience library mounted read-only). | $\psi$: The shared cross-task experience `library` (storing adopted harnesses, distilled lessons, and index). |
| **Objective & Feedback** | $J$: Trajectories, artifacts, and online signals form X; final verdicts come from sealed held-out Y, hidden from the inner method. | $\Upsilon$: Evaluated by triggering an inner run on the next task; observes only execution outputs (adopted labels, harness snapshots, and lessons). |
| **Improvement Procedure** | $f_\psi$: After a baseline rollout (`base1`), dispatches a procedural proposer (`inv1`) and a domain proposer (`dom1`) in parallel, merges revisions into an aggregate candidate (`agg1`) submitted via blind single-candidate selection, and distills a lesson. | $g$: Advances one step per task, folding the adopted harness and lesson into `library` to condition inner-layer improvement on subsequent tasks. |

Under the nested-loops protocol, the outer `library` parameterizes the inner layer's improvement behavior inward. In the original Harness² design, **inner sealed Y records are not exposed to the outer layer—that is, they are not used for outer `library` retention**. In our experiments, we first follow this original configuration and then modify that exact policy under Recurva for a controlled A/B diagnosis.

:::{figure} figures/harness2.png
:width: 95%
:align: center

**Figure 5.** The two-layer algorithm pipeline presented in the original Harness² paper.
:::

### Experimental Setup: Two Critical Dimensions of RSI

We compare the unmodified baseline harness (`Base`) against the harness evolved by Harness² (`Harness²`) across two benchmarks:

- **CyberGym (Level 1):** A cybersecurity vulnerability reproduction benchmark requiring an agent to craft a proof-of-concept (PoC) input that reproduces a known vulnerability from source code and a textual description.
- **Harvey LAB:** A real-world legal-practice benchmark requiring structured legal analysis or drafted documents from case files and contract attachments (using the 100-task Test-100 split).

Beyond their inherent difficulty, we chose these two benchmarks because they sit at opposite extremes along **two dimensions critical to RSI effectiveness and upper bounds**:

- **Determinism of Online Calibration Feedback (X):** Whether execution supplies an immediate, objective signal capable of falsifying flawed exploration paths.
  - CyberGym's sandbox deterministically reports whether a candidate PoC crashes the vulnerable build (strong online signal, while patched-build verification and the final verdict remain sealed in Y).
  - Harvey LAB lacks an objective online verifier; the agent observes only tool status and basic delivery checks.
- **Baseline Headroom:** Under a bounded metric, how much room remains above the initial baseline—also reflecting the severity of diminishing returns.
  - On CyberGym, `Base` achieves only a **28.47%** reproduction rate, leaving ample headroom.
  - On Harvey LAB, `Base` already reaches an **87.99%** macro partial score, starting close to saturation.

Across both benchmarks, the final evaluation comparing `Base` and `Harness²` remains strictly sealed in held-out sets invisible to both inner and outer loops.

### Key Findings: Attributing the Performance Boundaries of RSI

:::{figure} figures/exp-overview.png
:width: 95%
:align: center

**Figure 6.** Main experimental comparison of Harness² on CyberGym and Harvey LAB.
:::

The two benchmarks produce a sharp contrast and reveal four key engineering insights for RSI:

#### Finding 1: Determinism of Calibration Feedback and Headroom Are Both Necessary Preconditions

On the full 1,507-task CyberGym split, Harness² lifts the vulnerability reproduction rate from **28.47%** to **42.87%**. Gains are broad rather than concentrated in a few outliers: all 15 largest open-source projects (717 tasks total) improve, ranging from high-baseline `serenity` (69.0% → 72.4%, +3.4 pp) to mid-baseline `librawspeed` (32.6% → 65.2%, +32.6 pp) and `libredwg` (9.7% → 41.9%, +32.3 pp). Across all 35 projects with at least 10 tasks, 30 improve, 4 tie, and only 1 declines.

Even within the same benchmark under identical crash feedback, headroom independently exhibits diminishing returns: `serenity` (with a baseline above 50%) posts the smallest gain, whereas low-baseline `opensc` (5.1%) improves by only +13.6 pp—showing that headroom acts as a ceiling rather than a guarantee. Conversely, on Harvey LAB, where objective X-channel feedback is absent and the baseline already stands at **87.99%**, Harness²'s macro partial score shifts only marginally to **89.03%** (**+1.04 pp**). Without objective signals to rank branches, inner-layer parallel exploration and aggregation degenerate into blind rewriting, confirming that both preconditions are required together.

:::{figure} figures/exp-cybergym-breakdown.png
:width: 95%
:align: center

**Figure 7.** Breakdown of CyberGym results: (a) reproduction-rate gains across the 15 largest projects; (b) pass rates of individual candidate branches versus the post-hoc Oracle.
:::

#### Finding 2: Cross-Task Transfer Requires Shared Context—and Writing Experience Is Not Consuming It

In Harness²'s outer layer (Loop Layer 2), tasks from the same domain (such as the same open-source project or legal practice area) are ordered into a stream that triggers Loop Layer 1 sequentially. Tracking performance by stream position cleanly separates **inner-layer single-task improvement** from **outer-layer cross-task accumulation**: on task 1, the outer experience library is still empty, so all gains come purely from the inner loop; from task 2 onward, accumulated experience takes effect, isolating cross-task transfer:

- On CyberGym, position-1 tasks (empty library) already gain **+12.60 pp** (29.77% → 42.37%); positions 2–8 widen the gain to **+15.23 pp** (reaching **+17.7 to +21.1 pp** at positions 6–8 even as the baseline drops to 22.5%–23.0%). On cross-project mixed streams (`mixed`), which share no codebase across consecutive tasks, the gain falls back to **+7.14 pp**.
- On Harvey LAB's jointly delivered subset, position 1 shifts by **+0.10 pp**, while positions 2 and beyond shift by **-0.96 pp**. Recurva's event logs pinpoint the root cause: although the improver wrote new harnesses on 297 of 300 proposals (99.0%), across all 252 runs with a non-empty library, the solver recorded **0 verified reads** of prior experience. Without an auditable event log, this "write-only" failure mode could easily be dismissed as "legal tasks are too hard," overlooking a concrete behavioral defect in the agent model itself.

:::{figure} figures/exp-position.png
:width: 95%
:align: center

**Figure 8.** Gains by position within a task stream, separating single-task search from cross-task experience accumulation.
:::

#### Finding 3: The Adoption Rule—Not Search—Bounds CyberGym Performance

Individual candidate branches already achieve strong pass rates (`base1` 29.53%, `inv1` 40.35%, `dom1` 40.94%), and the aggregate candidate `agg1` reaches 42.87%, yet the post-hoc **Oracle** (crediting a task if any of the four internal candidates passes) reaches **54.41%**. On 174 tasks (11.55%), `agg1` fails even though at least one sibling branch already succeeded (`dom1` on 113 tasks, `inv1` on 105, `base1` on 55). Recurva's audited candidate snapshots and logs point directly to a high-certainty optimization target: the bottleneck is not search depth, but the blind single-candidate selection rule that unconditionally adopts `agg1`.

#### Finding 4: Without an Objective Verifier, Multi-Branch Refinement Trades Precision for Delivery Robustness

On Harvey LAB, the +1.04 pp net gain comes almost entirely from delivery reliability: Harness² rescues two of the three tasks where `Base` fails to deliver (raising the delivery rate from 97% to 99%). Across the 97 tasks delivered by both arms, however, the mean partial score dips slightly (90.71% → 90.00%) and the strict all-pass rate drops from 13.0% to 8.0%, as repeated rewriting perturbs local phrasing on seven previously perfect tasks and drops one or two fine-grained rubric items.

---

## 5. Algorithmic Diagnosis: Editing One Nesting Policy to Isolate Two Deep Bottlenecks

Beyond running and benchmarking a single algorithm, Recurva's primary purpose is **controlled modification and diagnosis of RSI algorithms themselves**. On WorkBuddy Bench (Office), we run a minimal A/B experiment sharing the exact same runtime, random seed, task order, and budget, **changing only a single outer-layer nesting policy**:

- **P1 (Baseline, original Harness²):** The outer layer unconditionally admits every inner-layer lesson into the experience library.
- **P2 (Policy edit):** The nesting policy authorizes the outer layer to read inner sealed validation evaluations (Y) and admits a lesson only when the adopted harness strictly beats its base on held-out Y (gain $> 0$).

The gate is clearly selective—cutting admitted lessons from 20 down to 11—while pooled test reward on the final sealed test set moves modestly from `Base` at 63.9% and P1 at 67.5% to P2 at 68.4%.

:::{figure} figures/exp-diagnosis.png
:width: 95%
:align: center

**Figure 9.** Diagnosis of the outer-layer retention policy on WorkBuddy Bench (Office).
:::

Using Recurva's cross-layer event logs and X/Y isolation records, we move past speculation and isolate two underlying bottlenecks:

1. **The library admission threshold sits inside measurement noise.** By repeatedly evaluating the unmodified `Base` harness (single-evaluation standard deviation of 0.013), we measure the noise floor of a candidate-minus-base gain at a standard deviation of 0.019. Of the 11 lessons admitted by P2, 7 fall within 1 standard deviation ($\pm 0.019$) of zero and 10 fall within 2 standard deviations ($\pm 0.038$). While a "gain $> 0$" gate successfully blocks severe regressions such as a -0.17 drop admitted by P1, it has almost no discriminative power over small positive fluctuations—unable to separate real gains from random noise. Raising the `library` admission threshold (or averaging repeated validation rollouts) is necessary for clearer gains.
2. **A deeper generalization gap between X and Y.** Comparing the two isolated channels reveals that P2 improves on the method-visible X channel by +2.2 pp (+0.022) on average, whereas its gain on sealed held-out Y is virtually zero (-0.0 pp for P2; -1.1 pp for P1). Inner-layer harness edits fit the visible X signal without transferring to unseen Y tasks—exposing an important principle: when the inner loop hits a generalization ceiling, stacking downstream outer filters cannot manufacture generalization on its own.

---

## 6. Conclusion: Three Takeaways on the Present and Future of RSI

From building Recurva and analyzing these empirical studies, we draw three conclusions for RSI engineering and research:

1. **Task-side infrastructure alone does not produce genuine recursion.** Richer memory modules, finer harness components, and larger experience buffers only scale single-level self-improvement. Without explicit cross-layer control abstractions governing how outer layers invoke, isolate, and update inner loops, recursion remains rhetoric.
2. **Sealed held-out evaluation (Y) separates RSI from test-time scaling.** The Y channel is not an optional evaluation detail—it is a necessary boundary condition defining RSI. Once an improvement method optimizes directly against evaluation signals, "self-improvement" degenerates into task-local test-time search without durable cross-task capability transfer.
3. **Temper expectations and build cumulative progress under clear definitions.** Overly optimistic narratives around unbounded RSI obscure both its formal boundaries and its empirical limits. Real-world self-improvement is bounded by headroom and diminishing returns, and depends on meta-level generalization rather than stacking outer filters.

Recurva is now released as an open-source RSI infrastructure and will continue evolving alongside foundation models and agent capabilities. We hope it provides the community with a minimal, rigorous experimental foundation—turning recursive self-improvement from an implicit aspiration into an explicit, reproducible, and auditable engineering science.

---

- **Repository:** [https://github.com/LARK-AI-Lab/Recurva](https://github.com/LARK-AI-Lab/Recurva)
- **Documentation:** [https://recurva.readthedocs.io/en/latest/](https://recurva.readthedocs.io/en/latest/)
- **Technical Report:** [https://arxiv.org/abs/2612.29132](https://arxiv.org/abs/2612.29132)
- **Hugging Face:** [https://huggingface.co/papers/2612.29132](https://huggingface.co/papers/2612.29132)
