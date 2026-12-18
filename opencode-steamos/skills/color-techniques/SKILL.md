---
name: color-techniques
description: "Use when designing palettes, gradients, or fixing clashes."
version: 0.1.0
author: egigoka, Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [color, colour, design, palettes, gradients, contrast, branding]
    related_skills: [design-md, claude-design, popular-web-designs]
---

# Color Techniques

Nine practical color-system techniques for UI, branding, posters, packaging, and visual assets, distilled from Satori Graphics ("NEW Colour Techniques That Feel Like Cheating!", `https://youtube.com/watch?v=lLMYYKgX39I`). Apply these when building a palette from scratch, adapting a strict brand system, unifying photography, or diagnosing why a color scheme feels flat, garish, or illegible.

## When to Use

- Building a color palette or token set for a UI, brand system, deck, poster, or product line.
- Creating visual variety across variants/screens without breaking a strict 2–3 color brand palette.
- Fixing muddy gradients, vibrating/clashing adjacent colors, or "technically correct" schemes that feel off.
- Making unrelated photography feel cohesive across a campaign or page.
- Auditing readability and contrast for mobile or small-scale views.
- Don't use for: purely mechanical token-file formatting without color-choice decisions (use `design-md`).

## Quick Triage

| Symptom / Goal | Technique to Apply |
|---|---|
| Need variety across variants under a strict palette | #1 Rotate dominant surface area (70/20/10) |
| Photos in a set look disconnected | #2 3-stop Gradient Map + channel Curves |
| Forced client colors clash or flatten together | #3 Insert a neutral hairline separator |
| Linear gradient turns muddy/gray in the middle or bands | #4 Add harmonious midpoint stop + noise/dither |
| Palette feels arbitrary or unfocused | #5 Assign functional jobs before picking hues |
| Design looks cheap, basic, or childish | #6 Shift primaries to deeper, richer tones |
| Text looks fine on desktop but fails on mobile | #7 Contrast checker + 50% / 25% scale-down test |
| Textbook hue scheme feels garish or tense | #8 Lower saturation and shift brightness |
| Need a balanced palette quickly | #9 Sample from brief-aligned real-world imagery |

## The 9 Techniques

### 1. Create Variety by Rotating Surface Area (Strict Palette)
When a brand or client restricts you to a tight palette (e.g., 3 colors) across a multi-item range (SKUs, cards, posters, campaign tiles), do **not** invent extra colors. Keep the exact same hues and rotate which color holds the dominant surface area (~70/20/10 dominant / secondary / accent):
- **Promote an accent to primary:** A color used only as a small badge or label on variant A can cover 70%+ of variant C.
- **Reassign contrast ink:** Swap the remaining two colors between typography/illustrations (~20%) and label/accent blocks (~10%) so legibility holds on every variant.
- **Guardrail:** Check whether brand guidelines mandate fixed color proportions before rotating dominance.

### 2. Unify Unrelated Photos With Gradient Maps + Curves
To make disparate photographs read as one campaign:
1. Add a **3-stop Gradient Map** (`0%` shadow, `50%` midtone, `100%` highlight; Smooth method) mapped to your project palette.
2. **Lower the adjustment layer opacity** so original photo colors show through slightly while sharing the same tonal ballpark.
3. **Spot-correct remaining casts with per-channel Curves:** If one photo still leans off-tone (e.g., a purple cast in the background), pull down the offending channel in midtones/upper midtones (e.g., Blue curve dipped below the diagonal shifts blue toward yellow, warming out purple).

### 3. Defuse Client Color Clashes With a Neutral Separator
When forced to pair two high-chroma, similar-value colors directly adjacent (such as hot pink and crimson red), the seam vibrates and the layout flattens. If you cannot remove a color or change print finishes:
- Insert a **neutral buffer** (typically crisp white, or a dark neutral) directly along the border where the two hues meet.
- If the client pushes back on adding "too much" of the neutral, use a **very thin hairline** (roughly the stroke width of display lettering) wrapping continuously across the seam. Even a hairline breaks optical vibration without changing the palette.

### 4. Fix Muddy Complementary Gradients
Linear RGB interpolation between complementary colors (e.g., saturated orange to cyan `#3FC6FF`) passes through a desaturated brownish-gray dead zone and often bands.
1. **Insert a midpoint stop** with a hue that bridges both endpoints cleanly (often lighter/cleaner, nudged off-center where needed—e.g., pale sky/mint around ~60–65% location rather than rigid 50%).
2. **Fine-tune with RGB sliders** (or interpolate in OKLCH/OKLab in CSS/web tools) until the dead zone disappears.
3. **Adjust stop positions and midpoint diamonds** to smooth transitions and reduce banding.
4. **Add subtle noise / dithering** (or enable Dither) when banding persists on large fills.

### 5. Give Every Color a Job Before Opening the Color Picker
Before choosing hex values, write down the functional jobs the layout requires—for example:
1. **Canvas / Background** (subdued, recedes so content leads — e.g., Charcoal `#15161A`)
2. **Primary Copy & Headline** (high legibility — e.g., warm Ivory `#F1E8D9`)
3. **Supporting Metadata** (intentionally low-contrast recession — e.g., muted slate gray)
4. **Focal Personality** (carries brand/illustration character — e.g., Lilac `#B27ECE`)
5. **Directional / Next-Step Accent** (sparingly guides eye to CTA — e.g., Lime `#C9F13A`)

Workflow: start with the client's signature color, test where it works, and **only add another color when a required job cannot be done by existing colors**. Document every swatch in the brand guide / token file with its explicit job attached.

### 6. Swap Flat Primaries for Richer, Deeper Tones (Luxury / Prestige)
Pure, full-brightness primaries (pure red, neon green, basic blue) frequently make a design feel low-budget or juvenile.
- **Deepen and slightly desaturate:** Swap bright green -> forest green, pure red -> burgundy/wine, basic blue -> deep navy.
- **Restrained elevation:** Optionally add a *hint* of metallic accent (subtle gold), a soft gradient, or fine tactile texture (velvet/paper grain). Keep metallic/texture touches minimal.

### 7. Test Contrast With Ratio Checkers AND 50% / 25% Scale-Downs
A pairing that looks crisp on a large desktop monitor (e.g., pastel blue text on warm beige) can collapse on mobile or thumbnails.
1. Run an accessibility contrast checker (WCAG ratios, e.g., Coolors Contrast) on all text/background pairs.
2. **Shrink the full design to 50% and 25%** of its original size and inspect visually—even pairs that technically pass or look distinct at 100% can suffer **midtone clash** and blur together when scaled down.
3. Fix by darkening text or lightening background (adjusting brightness/saturation), not merely bumping font size.

### 8. Adjust Saturation and Brightness, Not Just Hue
When a textbook color harmony (complementary purple + yellow, analogous greens) feels garish or creates eye fatigue, the hue relationship is usually fine—intensity is the culprit.
- **Pull back saturation and rebalance value** (e.g., neon purple + electric yellow -> soft pastel lavender + muted ochre/burnt yellow).
- **Bonus simplification:** Lightening a heavy dark-saturated container can let you unify typography into a single ink color (e.g., all dark text) instead of juggling white text on some blocks and black text on others.

### 9. Extract Balanced Palettes From Brief-Aligned Imagery
When you need a cohesive palette quickly without trial-and-error:
1. Pick a real-world photograph, vintage poster, or styled interior that **matches the brief's domain and mood** (e.g., urban streetwear imagery for a streetwear brand).
2. Extract a ~5-swatch palette with an image picker (Coolors Image Picker, Adobe Color, or programmatic k-means sampling) and fine-tune individual sample pins.
3. Real-world lighting naturally balances hue, saturation, and contrast—then assign each extracted swatch a job (#5) and verify contrast (#7).

## Verification

Before finalizing any color palette, theme, or visual asset:
- [ ] Every swatch has one named functional job (canvas, copy, metadata, focal, CTA) — no orphan decorative colors.
- [ ] Adjacent high-chroma colors either differ clearly in value or have a neutral separator.
- [ ] Gradients have no muddy gray dead zone or harsh banding (midpoint stop / OKLCH / dither applied).
- [ ] Text/background pairs pass contrast checks AND remain sharp when visually viewed at 50% and 25% scale.
- [ ] Primary/accent hues are calibrated in saturation and brightness for the intended tone (no unintentional neon glare or flat-primary look).
