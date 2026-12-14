Recurva
=======

A lean runtime for designing, running and observing **recursive
self-improvement** algorithms.

An RSI algorithm improves an artifact — a prompt, a harness, a policy, a set of
skills — by repeatedly proposing changes and measuring them. Recurva gives
that loop a shape: a *layer* declares what it optimizes, a *Method* proposes
candidates, *Evaluators* measure them, and the runtime keeps the measurement
honest by sealing the evaluation the Method is not allowed to see.

That last part is the whole point. The discipline the runtime enforces is the
separation of **X**, the feedback a Method may read, from **Y**, the evaluation
sealed from it. Without that separation an algorithm optimizes its own scorer
and the result means nothing.

.. toctree::
   :maxdepth: 2
   :caption: Get Started

   get-started/installation.md
   get-started/quickstart.md
   get-started/core-concepts.md

.. toctree::
   :maxdepth: 2
   :caption: Guides

   guides/defining-a-layer.md
   guides/methods.md
   guides/evaluators.md
   guides/feedback-and-retention.md
   guides/budgets.md
   guides/nested-layers.md
   guides/models.md
   guides/resume.md
   guides/observability.md
   guides/api-reference.md

.. toctree::
   :maxdepth: 2
   :caption: Recipes

   recipes/index.md
   recipes/single-layer-search.md
   recipes/test-time-adaptation.md
   recipes/accumulation.md
   recipes/meta-optimization.md

.. toctree::
   :maxdepth: 2
   :caption: Examples

   examples/harness2.md
   examples/harvey.md

.. toctree::
   :maxdepth: 2
   :caption: Development

   development/workflow.md
   development/contributing.md

Indices
=======

* :ref:`genindex`
* :ref:`search`
