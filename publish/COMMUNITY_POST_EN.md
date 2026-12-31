# Node Render automatically balances Cycles workloads across a Flamenco farm

When I gave my laptop and desktop 400 samples each, the laptop spent about 65 seconds sampling and the desktop took 173. I built Node Render to reduce that gap by assigning work according to each computer's measured speed.

On the same Barbershop frame, Node Render used saved timings to assign 594 samples to the laptop and 206 to the desktop. Their sampling times came within nine seconds of each other. The job took 147.77 seconds, down from 212.99 seconds with a 50/50 split. The laptop alone still won by 9.55 seconds on this scene. On Monster, the two machines saved 15.44 seconds.

You can select up to 32 computers on an existing Flamenco farm. For animation, each Worker takes another frame as soon as it finishes. I've tested two physical machines so far, and I'd love to hear from people running larger farms or different hardware combinations. Timing comparisons, small reproducible bug reports and pull requests are welcome for the 0.4.5 public beta.

[Project, setup and test details](https://github.com/maxumixyz/node-render) · [Download](https://github.com/maxumixyz/node-render/releases/tag/v0.4.5)
