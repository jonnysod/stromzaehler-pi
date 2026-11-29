# Digit models (third party)

The models in this folder are **not** part of this project's own code. They are
taken unchanged from [AI-on-the-edge-device](https://github.com/jomjol/AI-on-the-edge-device)
by jomjol (Josef Müller) and contributors, and are used under their licence,
included unchanged as [`Licence.md`](Licence.md): free for private,
non-commercial use, modification and distribution; any commercial use needs a
separate licence from the rights holder.

| File | Source path | Purpose here |
|---|---|---|
| `dig-cont_0900_s3_q.tflite` | `sd-card/config/dig-cont_0900_s3_q.tflite` | reader: continuous value per digit roll (10 outputs) |
| `dig-class11_1910_s2_q.tflite` | `sd-card/config/dig-class11_1910_s2_q.tflite` | raw value for comparisons only (digit 0–9 or `N`, 11 outputs) |

Version: upstream commit `0b3a6e105738d61ae3d546102e0027222052bb4b`
("Update tflite (#3687)", 2025-04-06), latest release at download time `v16.1.0`.
Downloaded 2026-11-28.

SHA-256:

```
8f719c03e69d077809ac8bb20d2f79e73172eac652b18dc8d021952b68262a58  dig-cont_0900_s3_q.tflite
e1e3d55153c05df8297d1ff24d3cd1a4d3bc4dbefd0ddd0c9a31b6252721205f  dig-class11_1910_s2_q.tflite
```

Input: 20 × 32 px (width × height), 3 channels, float values 0–255.
How the outputs are turned into a value is described in `boxen.py`
(`jomjol_decode`, after `ClassFlowCNNGeneral.cpp`, case `DoubleHyprid10`).

For commercial use: remove this folder and train own models (e.g. on own photos).
