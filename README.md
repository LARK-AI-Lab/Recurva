<p align="center">
  <br><br>
  <img src="assets/Recurva-capital-color.png" alt="Recurva" width="420">
  <br><br>
</p>

<p align="center">
  <a href="https://lark-ai-lab.github.io/Recurva/"><img src="https://img.shields.io/badge/Website-Recurva-2B409D" alt="Website"></a>
  &nbsp;
  <a href="https://arxiv.org/abs/2612.29132"><img src="https://img.shields.io/badge/arXiv-Technical%20Report-B31B1B" alt="Technical Report"></a>
  &nbsp;
  <a href="https://huggingface.co/papers/2612.29132"><img src="https://img.shields.io/badge/Hugging%20Face-Papers-FFD21E?logo=huggingface" alt="Hugging Face Papers"></a>
  &nbsp;
  <a href="https://lark-ai-lab.github.io/Recurva/docs.html"><img src="https://img.shields.io/badge/docs-Read%20the%20Docs-8A2BE2" alt="Documentation"></a>
</p>

https://github.com/user-attachments/assets/d0fa38d3-e721-459a-96c3-57bb17b5fd70

<!-- ## News -->

<!-- - **2026-12-15** — Release Recurva v0.0.1 -->

## Why Recurva?

Recurva is a Python framework for **recursive self-improvement (RSI)**. Its [nested-loop protocol](docs/source_en/guides/nested-layers.md) lets you **compose different improvement algorithms at any depth through a single interface**.

Each layer is a complete improvement process. Its method can become the optimization target of another layer. The loops nest because the higher layer evaluates a proposed method by running the layer below it and measuring the gains it produces.

For example, one layer edits an agent’s harness, a second searches for better editing strategies, and a third can improve how that search explores new strategies. Each can use its own algorithm without changing how the layers fit together.

## Quick Start

### Installation

From the repository root, install Recurva with Python 3.12+. This example needs no API key or external data.

```bash
python -m pip install -e .
```

### Define Your First Loop Layer

Create `search.py` in the repository root. Use the [recipe's search method and evaluator](recipes/meta_optimization/recipe.py) to tune a classification threshold.

```python
import asyncio

from recurva import Controls, Experiment, LayerDefinition, primary_metric
from recipes.meta_optimization.recipe import Accuracy, InnerSearch

layer = LayerDefinition(
    name="threshold",
    targets={"policy": {"threshold": 50.0}},
    method=InnerSearch,
    x={"train": Accuracy("train")},        # Feedback available during search
    y={"heldout": Accuracy("heldout")},    # Scores hidden from the search
    objective_y=primary_metric("accuracy"),
    controls=Controls(max_steps=3),
)
```

### Run and Observe

Append these lines to `search.py` to run three steps and print the retained candidate's accuracy.

```python
params = {"task": "a", "initial_step": 10.0, "decay": 0.5}
exp = Experiment("runs/search")
result = asyncio.run(exp.run(layer, params=params))
print(result.objective_y[result.retained[0]])
```

```bash
python search.py
python -m recurva.report runs/search
```

The script prints `0.9`. Set `initial_step` to `20.0` and rerun with `runs/search-20` to see how the score changes.

### Go Recursive

Let an outer loop tune `initial_step` and `decay` by running the same threshold search across multiple tasks.

```bash
python -m recipes.meta_optimization.recipe --out runs/meta
python -m recurva.report runs/meta
```

See [how to read the results](docs/source_en/recipes/meta-optimization.md#reading-the-results).


### Vibe RSI

Use Recurva’s [SOP](skills/SOP.md) and [development skills](skills/README.md) with your coding assistant to design, implement, and test your RSI algorithm.

```
Read skills/SOP.md and walk me through it.
```


### Explore More

[Core concepts](docs/source_en/get-started/core-concepts.md) ·
[Recipes](recipes/README.md) ·
[WorkBuddy](examples/harness2/README.md) ·
[Harvey LAB](examples/harvey/README.md) ·
[Development skills](skills/README.md) ·
[Observability](docs/source_en/guides/observability.md)


## Roadmap

- [ ] **Support model training**
  - [ ] Training data synthesis and management
  - [ ] Supervised fine-tuning (SFT)
  - [ ] Reinforcement learning (RL)
  - [ ] On-policy distillation (OPD)

## Acknowledgement

We thank the [Harness²](https://github.com/google-research/harness2) authors for sharing their implementation.

## Citation

```bibtex
@misc{xu2026recurvaexplicitrecursiveselfimprovement,
  title={Recurva: Explicit Recursive Self-Improvement via Nested Loops},
  author={Yilong Xu and Zilin Wang and Hangyu Ran and Shuangjie Fan and Zhuang Yu and Minrui Xu and Jiaqi Yuan and Haochen Tan and Zhong-Zhi Li and Chang Shu and Zihao Zhou and Xiao Liang and Shiyu Ni and Jingzhe Zhu and Shijie Zhang and Qingqing Sun and Yinhong Liu and Zhijiang Guo},
  year={2026},
  eprint={2612.29132},
  archivePrefix={arXiv},
  primaryClass={cs.CL},
  url={https://arxiv.org/abs/2612.29132},
}
```
