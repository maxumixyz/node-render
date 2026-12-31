# I used an NVIDIA laptop and an Intel desktop to render one Cycles image

My desktop was often sitting idle while I waited for Blender on my laptop. I built Node Render so the two machines could share the same frame, even with different GPUs.

In one Barbershop run, my laptop rendered 594 samples and my desktop rendered 206. The two computers finished sampling within a few seconds of each other. Once I included the merge, the laptop alone still won by 9.55 seconds. On Monster, the two machines saved 15.44 seconds.

Node Render runs on an existing Flamenco farm. You can also distribute whole animation frames. I'm releasing 0.4.4 as a public beta and would love to see timings from other hardware combinations. Small reproducible bug reports and pull requests are welcome.

[Project, setup and test details](https://github.com/maxumixyz/node-render) · [Download](https://github.com/maxumixyz/node-render/releases/tag/v0.4.4)
