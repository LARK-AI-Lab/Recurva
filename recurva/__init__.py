"""recurva — a lean runtime for designing, running and observing RSI algorithms.

Typical use::

    from recurva import (Commit, Candidate, Controls, Experiment, InnerLayer,
                                LayerDefinition, MethodBase, NestingPolicy, primary_metric)

    class MyMethod(MethodBase):
        async def step(self, ctx):
            base = ctx.read_json(ctx.targets.base("policy"))
            views = ctx.feedback.views()            # released X feedback only
            proposal = ctx.put_json(improve(base, views))
            return Commit([Candidate({"policy": proposal})])

    layer = LayerDefinition(name="inner", targets={"policy": {...}}, method=MyMethod,
                            x={"calib": MyXEvaluator()}, y={"heldout": MyYEvaluator()},
                            objective_y=primary_metric("score"), controls=Controls(max_steps=5))
    result = await Experiment("runs/exp1").run(layer)

See the README and docs/source_en/get-started/core-concepts.md for the layer architecture.
"""

from .budget import BudgetExceeded
from .models import ChatResponse, FakeProvider, ModelProvider, OpenAIProvider, load_dotenv
from .runtime import Experiment, TreeValue, run
from .sdk import EvalContext, RunContext, StepContext, SyncModel
from .store import Snapshot, Store
from .types import (
    Abort,
    Budget,
    Candidate,
    ChildView,
    Commit,
    CommittedCandidate,
    Controls,
    EvaluationRecord,
    Evaluator,
    Executor,
    FeedbackView,
    InnerLayer,
    LayerDefinition,
    Limit,
    Method,
    MethodBase,
    NestingPolicy,
    RunResult,
    Scored,
    feedback_full,
    feedback_metrics,
    primary_metric,
    retain_best,
    retain_none,
)

__all__ = [
    "Abort",
    "Budget",
    "BudgetExceeded",
    "Candidate",
    "ChatResponse",
    "ChildView",
    "Commit",
    "CommittedCandidate",
    "Controls",
    "EvalContext",
    "EvaluationRecord",
    "Evaluator",
    "Executor",
    "Experiment",
    "FakeProvider",
    "FeedbackView",
    "InnerLayer",
    "LayerDefinition",
    "Limit",
    "Method",
    "MethodBase",
    "ModelProvider",
    "NestingPolicy",
    "OpenAIProvider",
    "RunContext",
    "RunResult",
    "Scored",
    "Snapshot",
    "StepContext",
    "SyncModel",
    "Store",
    "TreeValue",
    "feedback_full",
    "feedback_metrics",
    "load_dotenv",
    "primary_metric",
    "retain_best",
    "retain_none",
    "run",
]
