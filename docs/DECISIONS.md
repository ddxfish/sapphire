# Decisions

A **decision engine** answers closed questions about a situation: yes or no, pick one of these, where on this scale. It doesn't write text. It reads the situation once and gives a probability for every option, usually in 10-50 ms on a local GPU. Plugins use it for the many small calls where a whole LLM turn would be slow and wasteful: what a game character does next, whether a message needs an answer, which way to route something.

Sapphire has the engine; nothing in core uses it yet. Plugins call it.

## Setting it up

**Settings > Decisions** picks the engine. There are two ways to get one.

**On an LLM provider you already have.** On the LLM page, open the provider's card and tick **⚖ Decisions**. Name a decision model on that server (**Detect** lists the ones a local server has), and leave Dialect on Auto. The provider now shows up as an engine on the Decisions tab. It uses the same server, key and network route as the chat.

**On its own server.** Pick one of these on the Decisions tab and fill in the address and model:

| Engine | For | Address |
|---|---|---|
| SystemOne server | LM Studio, llama.cpp, Ollama, Kev serve | the server's root or its `/v1` (LM Studio: `http://127.0.0.1:1234/v1`) |
| OpenAI-style Decisions | OpenAI, OpenRouter, LM Studio's `/v1/decisions` | the API base (`https://openrouter.ai/api/v1`) |
| Gemini Decisions | Google | leave blank; just the key |

Save, then press **Test**. It asks about a starving villager and should answer *eat*. **Test with an image** sends a small blue picture, so it shows whether your model can see.

### Which model

A decision model is **its own kind of model**. A chat model can't answer here, and servers refuse it. Some that work:

- **d1-omni-2b** (Liquid): small and fast (about 10 ms on a GPU), and it sees images. A good first pick.
- **kev-4b** (open, Apache-2.0): text only, and a little better at reasoning about cause and effect.
- **gemini-decision-2** (Google, cloud), **gpt-6-luna** (OpenAI, cloud), **jaredpalmer/kev-4b** on OpenRouter (cloud, cheap).

In LM Studio, download the **GGUF** build. MLX builds of decision models get listed as chat models.

## Privacy and cost

- **A private chat's words never go to a cloud engine.** A local or LAN engine answers as usual. A cloud one gives no answer, and the plugin uses its own fallback.
- **Caps (cloud engines only).** Past **Soft cap** decisions in a minute (default 120), a warning lands in the notification center, at most once every ten minutes. At **Hard cap** (default 600), cloud decisions are refused until the minute passes, so a plugin stuck in a loop can't run up a bill. 0 turns a cap off. Local engines are never counted.
- **The decision log is off by default.** Turned on (Advanced), every decision is written as one line to `user/decisions/YYYY-MM.jsonl`: the situation, the questions, the answers, and which plugin asked. It's for training a decision model on your own data later. A private chat's decisions are never written.

## How to ask well

These models are trained as classifiers: "which label fits this text". A test on 37 cases (2026-12-19) found that how you ask matters more than which model you use:

- **Describe the situation in words, not numbers.** "She is starving" works; "Food 4/100" gets a guess. With meters as numbers both models got 3 of 8 villager cases right, and with words 7-8 of 8.
- **Say what the question is for.** "Which option best meets her most urgent need?" beats "What does she do next?".
- **Say when each option fits.** `eat: "eat a hot meal (for someone hungry)"`.
- **Use real option names, not letters.** The names carry meaning.
- **Read the confidence.** Under about 0.4 the model is unsure: shuffling the options can change its answer. Treat that as "no strong answer".
- **The same question gets the same answer every time.** Use `sample()` when you want variety.

## For plugin authors

```python
from core import decisions

a = decisions.choice(
    "Mira is at the Tavern at 8 pm. She is fed and rested. Her old flame Tom just sat at the bar.",
    "Which option best fits what Mira wants right now?",
    {'flirt': 'flirt with someone she likes who is here', 'drink': 'buy a drink to unwind',
     'leave': 'go out to the square (nothing for her here)'},
    caller='my-plugin')
if a is None:                 # no engine, a dead server, a private chat on a cloud engine, the cap
    act = my_fallback()
elif a['confidence'] < 0.4:
    act = my_fallback()       # the model isn't sure
else:
    act = decisions.sample(a) # or a['pick'] for the top answer
```

- `decisions.decide(state, questions, images=None, timeout=None, caller='', provider=None)` asks several questions about one state in **one** call (the server answers them in parallel) and returns `{id: answer}` or **None**. It never raises.
- `choice()`, `noul()` (yes/no) and `score()` ask one question and return its answer or None.
- `decisions.ask(...)` is the same as `decide()` but raises `DecisionError` with the reason, for code that wants to show it.
- `state` is text, or a dict/list that goes as JSON (words work better; see above). `images` are PNG/JPEG/GIF/WebP bytes or `data:image/...;base64` URLs.
- `provider='llm:lmstudio'` asks a specific engine instead of the active one.

Questions:

```python
{'q1': {'type': 'noul',   'instructions': 'Would she say something out loud?'},
 'q2': {'type': 'choice', 'instructions': '...', 'options': {'key': 'when it fits', ...}},   # 2-255 options
 'q3': {'type': 'score',  'instructions': 'How angry is he?', 'levels': ['calm', 'irritated', 'angry', 'furious']}}
```

Answers:

| type | fields |
|---|---|
| noul | `pick` (bool), `p_true`, `top_p`, `confidence` |
| choice | `pick` (key), `probs` {key: p}, `top_p`, `confidence` |
| score | `pick` (level index), `label`, `expected` (probability-weighted level), `probs` {index: p}, `top_p`, `confidence` |

The numbers come from the probabilities, never from the server's own summary (engines disagree on what "score" and "confidence" mean). `confidence` is the server's own figure when it gives one, otherwise the top probability.

To ship an engine of your own, see [Provider Plugins](plugin-author/providers.md#decision--basedecider).

## Quick Troubleshooting

- **Test says "no decision provider is chosen"**: pick an engine and press Save Changes first. Test asks the saved engine.
- **"Invalid model identifier"**: that model isn't a decision model, or it isn't downloaded. Detect on the LLM card lists the ones the server has.
- **"this model can't see images"**: the model is text-only (kev-4b). Use d1-omni or a Gemini decision model for pictures.
- **Answers are near-even (about 0.2-0.3 each)**: the question is ambiguous to the model. Rewrite the situation in words and say when each option fits (see How to ask well).
- **A plugin gets no answers in private chats**: expected with a cloud engine. Use a local one.
