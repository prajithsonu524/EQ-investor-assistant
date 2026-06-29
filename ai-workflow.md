# ai-workflow.md

How AI was used to build the EquiTie investor assistant.

## 1. Which AI tools and models, and for what

Two separate uses: building it, and running it.

Building it. Claude Code did most of the scaffolding, the Pandas data layer, the Streamlit app, and the tests. I drove it through agentpeek and filepeek (agentpeek.dev and filepeek.dev), two open-source tools that make it easier to run Claude and read the files it touches.

Running it, inside the product. Google Gemini 3.5 Flash through the google-genai SDK, for intent routing, function calling, and turning the tool results into a natural-language answer.

Why Gemini 3.5 Flash, on the benchmarks rather than preference. This is a tool-calling system where the model only picks which deterministic function to call and explains the result, it never computes a number. Because accuracy lives entirely in our execution code, a Pro model's heavier, slower reasoning would be wasted spend.What matters most for this architecture is function-calling reliability, latency, and native SDK optimization. Gemini 3.5 Flash achieves an exceptional 83.6% on the MCP Atlas benchmark the modern standard for real world Model Context Protocol tool use while delivering output at a blazing 278 tokens per second.By pairing it with the official Google GenAI SDK, we unlock native first-party function calling that handles nested schemas, preserves property ordering, and auto-executes tool-call loops out-of-the-box. This gives us frontier-grade agentic reliability at roughly 40% less cost than the Pro tier. Because the model sits behind a configuration layer and is completely swappable, our stack choice is strictly driven by objective tool-use benchmarks and our own internal evaluations, not vendor lock-in
## 2. Roughly what percentage of the code was AI-generated

More than 90% was AI-generated and the 10% was cross checked and verified by me.

## 3. What I rejected or materially changed

- It fabricated a number in testing, so I changed how numbers reach it. I caught the model quoting a correct MOIC but inventing the cost basis and multiplying the two into a "current value" that no tool ever returned. I stopped letting the model format or derive figures, changed the tools to hand back pre-formatted strings it quotes word for word, and added a grounding check that flags any number that does not trace back to a tool result.
- I took arithmetic away from the model entirely. All the maths (balances, MOIC, FX, fees) lives in deterministic code, and the model is forbidden from calculating.
- I stopped it over-engineering. Left alone it kept adding modules and breadth. I cut scope back to the timebox, and even turned down a fix that was not required, because the brief rewards a narrow correct flow over coverage.
- I removed the investor id from every tool the model can call. The first version let the model pass an investor id, which is a prompt-injection hole. I bound the id server-side so the model cannot ask for another investor's data.
- A domain correction. It pulled all unpaid fees into "upcoming obligations". I excluded structuring fees, because those are one-time charges at close, not a forward obligation.

## 4. How I verified the answers were correct

Two layers.

First, deterministic tests that Claude wrote to my spec, anchored to real rows in the data, covering every trap: write-offs, exits, partial sales, multi-round companies, multiple currencies, unfunded commitments, and the identity that MOIC equals DPI plus RVPI.

Second, a manual acceptance test plan with a pass or fail box and a notes field for failures. I ran each case, compared the output against what the case study asks for, and held a high bar. Where an answer was only a partial match to the requirement, I marked it failed and wrote down why, rather than letting it pass.

The grounding check backs both up by catching any number that is not traceable to a tool result.

## 5. If I had an autonomous coding agent for another 8 hours

I would point it at building the development pipeline itself, as a set of Claude skills and agents, each with one job.

- A planning skill that turns the requirements into epics and stories. 
- A separate development agent that picks up a story, writes the code, and commits it to git. With each story being its own PR.
- A testing skill that writes and runs the tests for each feature.
- A deployment skill that ships it.

Then the human stays in the loop. A person tests what comes out, and if it does not meet the bar the feedback goes straight back to the development agent for that specific epic or story, along with any tech-debt items to track. The aim is to make the loop from requirement to tested, deployed feature mostly autonomous, with the human reviewing and steering rather than writing.
