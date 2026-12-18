Recurva documentation
=====================

Recurva is a Python framework for **recursive self-improvement** (RSI).
A layer defines what to improve, a Method proposes candidates, and
Evaluators measure them. The Method can use feedback **X** but cannot
read its own evaluation **Y** through the API.

Start with :doc:`installation <get-started/installation>` and run the
:doc:`five-step quick start <get-started/quickstart>`. The four
:doc:`recipes <recipes/index>` run without model credentials or containers.
The benchmark examples require external data and a model endpoint.

.. toctree::
   :maxdepth: 1
   :caption: Get Started

   get-started/installation.md
   get-started/quickstart.md
   get-started/core-concepts.md

.. toctree::
   :maxdepth: 1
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
   :maxdepth: 1
   :caption: Recipes

   recipes/index.md
   Single-layer search <recipes/single-layer-search>
   Test-time adaptation <recipes/test-time-adaptation>
   Accumulation <recipes/accumulation>
   Meta-optimization <recipes/meta-optimization>

.. toctree::
   :maxdepth: 1
   :caption: Examples

   examples/harness2.md
   examples/harvey.md

.. toctree::
   :maxdepth: 1
   :caption: Development

   development/workflow.md
   development/contributing.md
   citation.md

* :ref:`search`
