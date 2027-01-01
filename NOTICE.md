# EDA Arena 1.0 licenses and sources

## EDA Arena contributions

| Material | Terms |
| --- | --- |
| Original benchmark and framework code written by EDA Arena contributors | [MIT](LICENSE) |
| Original explanatory text, diagrams, package catalogs and compiled result summaries by EDA Arena contributors | [Creative Commons Attribution 4.0 International](https://creativecommons.org/licenses/by/4.0/) |

For attribution, credit **EDA Arena contributors, EDA Arena 1.0**, link to the project and the license, and indicate any changes. [Project](https://github.com/EDAArena/benchmark) · [Citation](CITATION.cff) · [CC BY 4.0 legal code](https://creativecommons.org/licenses/by/4.0/legalcode.en)

## Third-party material

Original contest statements, circuit designs, technology files, evaluators, upstream software and published reference results retain their respective terms. The scope of the EDA Arena licenses is limited to the contributors' own work. Preserve the copyright notices and license texts supplied with each component.

- **Inputs.** The fault testing task uses Verilog circuits from the EPFL Combinational Benchmark Suite. The SoC floorplanning task adapts the 100 FloorSet-Lite test designs by Uday Mallappa, Hesham Mostafa, Mikhail Galkin, Mariano Phielipp and Somdeb Majumdar to the contest interface, assigning 20 designs to development and 80 to evaluation. [EPFL license](https://github.com/lsils/benchmarks/blob/master/LICENSE) · [FloorSet data and CC BY 4.0 terms](https://huggingface.co/datasets/IntelLabs/FloorSet) · [FloorSet paper](https://arxiv.org/abs/2405.05480)
- **Evaluators.** The ICCAD 2024 gate sizing judge retains ASU-VDA-Lab’s BSD 3-Clause notices. The ISPD 2024 routing judge adapts the contest evaluator to check continuity using the edges counted for cost. [Gate sizing notice](tasks/iccad2024c/judge/evaluation.py) · [Routing source](https://github.com/liangrj2014/ISPD24_contest) · [Adapted evaluator](tasks/ispd2024_gr/judge/evaluator_v3.cpp)
- **Tools.** The environment manifests identify the packages used by each task and role. These include Yosys, ABC, OpenROAD, ASAP7, ngspice and verification tools. The package manifests list the files and checksums. [Tool inventory](https://huggingface.co/datasets/EDAArena/edaarena-dependencies-standard) · [Upstream notices](https://huggingface.co/datasets/EDAArena/edaarena-dependencies-standard/blob/main/THIRD_PARTY_NOTICES.txt) · [Environment locks](editions/1.0/)
- **References.** Competition teams, paper authors and tool developers contributed the results used to establish the public references. Each task lists its comparison rule and measurements. The interactive pages give source links and differences in test conditions. [Scoring](SCORING.md) · [References by task](https://edaarena.ai/#tasks)

## Solver deliveries

Each archive identifies the requested model and records the model serving each response. Traces, submitted programs and solver outputs may include third-party material. The respective model provider terms and any file-level licenses apply to those materials. The CC BY 4.0 grant covers EDA Arena’s own summaries and documentation. [Model and harness versions](evaluations/initial/models.json) · [Delivery records](evaluations/initial/README.md)

## Task sources

The first column links to the original event, problem or source dataset. The second links to the exact interface and rules used by this edition.

| Source | EDA Arena task |
| --- | --- |
| [IWLS 2026](https://github.com/alanminko/iwls2026-ls-contest/blob/main/IWLS_2026_Programming_Contest.pdf) | [Multi-Output Boolean Synthesis to AIG](tasks/iwls2026_synth/README.md) |
| [CPIPC 2023 P02](https://edaicisc.oss-cn-shanghai.aliyuncs.com/file/cacheFile/59a552b430094bbc80446f6e7b1c7011.pdf) | [Combinational Logic Optimization and Technology Mapping](tasks/cpipc2023_p02/README.md) |
| [CPIPC 2025 P04](https://edaicisc.oss-cn-shanghai.aliyuncs.com/file/cacheFile/2025/8/12/a6ee25babf37452189e1d7276f7695f2.pdf) | [FPGA dual-output LUT logic mapping](tasks/cpipc2025_p04/README.md) |
| [ICCAD 2024 A](https://www.iccad-contest.org/2024/Problems.html#:~:text=Reinforcement%20Logic%20Optimization) | [Reinforcement logic optimization for a general cost function](tasks/iccad24a/README.md) |
| [ICCAD 2019 A](https://www.iccad-contest.org/2019/problems.html#:~:text=Logic%20Regression%20on%20High%20Dimensional%20Boolean%20Space) | [Logic Regression on High Dimensional Boolean Space](tasks/iccad2019a/README.md) |
| [ICCAD 2021 A](https://www.iccad-contest.org/2021/Problems.html#:~:text=Functional%20ECO) | [Functional ECO with Behavioral Change Guidance](tasks/iccad2021a/README.md) |
| [IWLS 2022 AIG](https://github.com/alanminko/iwls2022-ls-contest/blob/main/IWLS_2022_Programming_Contest.pdf) | [Minimum-Size Multi-Output Boolean Synthesis to AIG (IWLS 2022)](tasks/iwls2022_synth/README.md) |
| [IWLS 2023 AIG](https://github.com/alanminko/iwls2023-ls-contest/blob/main/IWLS_2023_Programming_Contest.pdf) | [Minimum-Size Multi-Output Boolean Synthesis to AIG (IWLS 2023)](tasks/iwls2023_synth/README.md) |
| [IWLS 2023 XAIG](https://github.com/alanminko/iwls2023-ls-contest/blob/main/IWLS_2023_Programming_Contest.pdf) | [Minimum-Size Multi-Output Boolean Synthesis to XAIG (IWLS 2023)](tasks/iwls2023_xaig/README.md) |
| [IWLS 2024 AIG](https://github.com/alanminko/iwls2024-ls-contest/blob/main/IWLS_2024_Programming_Contest.pdf) | [Minimum-Size Multi-Output Boolean Synthesis to AIG (IWLS 2024)](tasks/iwls2024_synth/README.md) |
| [IWLS 2024 XAIG](https://github.com/alanminko/iwls2024-ls-contest/blob/main/IWLS_2024_Programming_Contest.pdf) | [Minimum-Size Multi-Output Boolean Synthesis to XAIG (IWLS 2024)](tasks/iwls2024_xaig/README.md) |
| [IWLS 2025 AIG](https://github.com/alanminko/iwls2025-ls-contest/blob/main/IWLS_2025_Programming_Contest.pdf) | [Minimum-Size Multi-Output Boolean Synthesis to AIG (IWLS 2025 Practical Suite)](tasks/iwls2025_synth/README.md) |
| [ICCAD 2026 C](https://www.iccad-contest.org/2026/Problems.html#:~:text=The%20FloorSet%20Challenge) | [SoC Floorplanning](tasks/iccad2026c/README.md) |
| [ISPD 2005](https://www.ispd.cc/contests/05/contest.htm) | [Standard-cell placement](tasks/ispd2005/README.md) |
| [ICCAD 2023 B](https://www.iccad-contest.org/2023/Problems.html#:~:text=3D%20Placement%20with%20Macros) | [3D placement with macros](tasks/iccad2023_pB/README.md) |
| [CPIPC 2024 P03](https://edaicisc.oss-cn-shanghai.aliyuncs.com/file/cacheFile/2024/8/7/745d61a664f54d4989de711dc04ff473.pdf) | [Hypergraph partitioning with logic replication for multi-FPGA systems](tasks/cpipc2024_p03/README.md) |
| [ICCAD 2017 C](https://www.iccad-contest.org/2017/Problem_C/default.html) | [Multi-Deck Standard Cell Legalization](tasks/iccad2017c/README.md) |
| [ISPD 2006](https://www.ispd.cc/contests/06/contest.html) | [ISPD 2006 Placement Contest (Density-Constrained Standard-Cell Placement)](tasks/ispd2006/README.md) |
| [ICCAD 2022 B](https://www.iccad-contest.org/2022/Problems.html#:~:text=3D%20Placement%20with%20D2D%20Vertical%20Connections) | [3D Placement with D2D Vertical Connections](tasks/iccad2022b/README.md) |
| [ICCAD 2024 B](https://www.iccad-contest.org/2024/Problems.html#:~:text=Power%20and%20Timing%20Optimization) | [Power and Timing Optimization Using Multibit Flip-Flop](tasks/iccad2024b/README.md) |
| [ICCAD 2024 C](https://www.iccad-contest.org/2024/Problems.html#:~:text=Scalable%20Logic%20Gate%20Sizing) | [Scalable Logic Gate Sizing Using ML Techniques and GPU Acceleration](tasks/iccad2024c/README.md) |
| [ICCAD 2025 C](https://www.iccad-contest.org/2025/Problems.html#:~:text=Incremental%20Placement%20Optimization) | [Incremental Placement Optimisation Beyond Detailed Placement](tasks/iccad2025_pc/README.md) |
| [ISPD 2026 BNS](https://github.com/ABKGroup/ISPD26-Contest) | [Post-Placement Buffering and Sizing](tasks/ispd2026_bns/README.md) |
| [TAU 2015 STA](https://sites.google.com/site/taucontest2015/) | [Incremental Static Timing Analysis and CPPR](tasks/tau2015_sta/README.md) |
| [ISPD 2009 CTS](https://www.ispd.cc/contests/09/ispd09cts.html) | [Clock Network Synthesis](tasks/ispd2009_cts/README.md) |
| [ICCAD 2026 D](https://www.iccad-contest.org/2026/tw/03_problems.html#:~:text=Timing%20Fixing%20by%20Useful%20Skew) | [Timing Fixing by Useful Skew](tasks/iccad2026d/README.md) |
| [ISPD 2010](https://www.ispd.cc/contests/10/ispd10cns.html) | [High-Performance Clock Network Synthesis](tasks/ispd2010/README.md) |
| [ICCAD 2018 B](https://www.iccad-contest.org/2018/problems.html#:~:text=Obstacle-Aware%20On-Track%20Bus%20Routing) | [Obstacle-Aware On-Track Bus Routing](tasks/iccad2018b/README.md) |
| [ICCAD 2020 B](https://www.iccad-contest.org/2020/problems.html#:~:text=Routing%20with%20Cell%20Movement) | [Routing with Cell Movement](tasks/iccad2020b/README.md) |
| [ISPD 2024 GR](https://liangrj2014.github.io/ISPD24_contest/#contest-introduction) | [GPU/ML-Enhanced Large-Scale Global Routing](tasks/ispd2024_gr/README.md) |
| [CPIPC 2025 P01](https://edaicisc.oss-cn-shanghai.aliyuncs.com/file/cacheFile/2025/8/11/1e213a00cbd94e2b91e997740753cb60.pdf) | [Multi-FPGA system-level routing with re-networking](tasks/cpipc2025_p01/README.md) |
| [ISPD 2008 GR](https://www.ispd.cc/contests/08/ispd08rc.html) | [ISPD 2008 3D Global Routing Contest](tasks/ispd2008_gr/README.md) |
| [ICCAD 2019 B](https://www.iccad-contest.org/2019/problems.html#:~:text=System-level%20FPGA%20Routing) | [System-Level FPGA Routing with Time-Division Multiplexing](tasks/iccad2019b/README.md) |
| [ICCAD 2021 B](https://www.iccad-contest.org/2021/Problems.html#:~:text=Routing%20with%20Cell%20Movement%20Advanced) | [Routing with Cell Movement Advanced](tasks/iccad2021b/README.md) |
| [EPFL combinational benchmarks](https://github.com/lsils/benchmarks) | [Combinational Single Stuck-at ATPG](tasks/combinational_stuck_at_atpg/README.md) |
| [CPIPC 2025 P03](https://edaicisc.oss-cn-shanghai.aliyuncs.com/file/cacheFile/2025/8/8/f34b1b410377421c9483063089ab178a.pdf) | [Layout multi-layer net tracing](tasks/cpipc2025_p03/README.md) |
| [CPIPC 2023 P10](https://edaicisc.oss-cn-shanghai.aliyuncs.com/file/cacheFile/2023/10/31/45331fb560104494b6b0074e84935b78.pdf) | [Very-Large-Scale Layout Pattern Matching](tasks/cpipc2023_p10/README.md) |
| [ICCAD 2018 A](https://www.iccad-contest.org/2018/problems.html#:~:text=Smart%20EC) | [Smart EC: Program-Building for Name Mapping](tasks/iccad2018a/README.md) |
| [ICCAD 2022 A](https://www.iccad-contest.org/2022/Problems.html#:~:text=Learning%20Arithmetic%20Operations) | [Learning Arithmetic Operations from Gate-Level Circuit](tasks/iccad2022a/README.md) |
| [ICCAD 2023 A](https://www.iccad-contest.org/2023/Problems.html#:~:text=Multi-bit%20Large-scale%20Boolean%20Matching) | [Multi-bit Large-scale Boolean Matching](tasks/iccad2023a/README.md) |
| [HWMCC 2024](https://hwmcc.github.io/2024/) | [Hardware Safety Model Checking with Certificates](tasks/hwmcc24_safety/README.md) |
| [ICCAD 2025 A](https://www.iccad-contest.org/2025/Problems.html#:~:text=Hardware%20Trojan%20Detection) | [Hardware Trojan Detection on Gate-Level Netlist](tasks/iccad2025a/README.md) |
