# PSD blend and layer-style cases

Written by `psd_cases.py` (this file is its `--table` output). Sources: Adobe Photoshop File Formats
Specification; W3C Compositing and Blending Level 1. Canvas 64 x 64, 8-bit RGB.

| file | key | what it tests | expected result from | status |
|---|---|---|---|---|
| blend_norm.psd | `norm` | normal: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | W3C Compositing and Blending Level 1 section 10.1.1 | formula |
| blend_diss.psd | `diss` | dissolve: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | needs a Photoshop reference | needs a Photoshop reference |
| blend_dark.psd | `dark` | darken: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | W3C Compositing and Blending Level 1 section 10.1.5 | formula |
| blend_mul.psd | `mul ` | multiply: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | W3C Compositing and Blending Level 1 section 10.1.2 | formula |
| blend_idiv.psd | `idiv` | color burn: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | W3C Compositing and Blending Level 1 section 10.1.8 | formula |
| blend_lbrn.psd | `lbrn` | linear burn: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | published formula: Wikipedia 'Blend modes' (descriptive, not Adobe's) | formula |
| blend_dkCl.psd | `dkCl` | darker color: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | needs a Photoshop reference | needs a Photoshop reference |
| blend_lite.psd | `lite` | lighten: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | W3C Compositing and Blending Level 1 section 10.1.6 | formula |
| blend_scrn.psd | `scrn` | screen: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | W3C Compositing and Blending Level 1 section 10.1.3 | formula |
| blend_div.psd | `div ` | color dodge: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | W3C Compositing and Blending Level 1 section 10.1.7 | formula |
| blend_lddg.psd | `lddg` | linear dodge (add): bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | published formula: Wikipedia 'Blend modes' (descriptive, not Adobe's) | formula |
| blend_lgCl.psd | `lgCl` | lighter color: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | needs a Photoshop reference | needs a Photoshop reference |
| blend_over.psd | `over` | overlay: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | W3C Compositing and Blending Level 1 section 10.1.4 | formula |
| blend_sLit.psd | `sLit` | soft light: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | needs a Photoshop reference | needs a Photoshop reference |
| blend_hLit.psd | `hLit` | hard light: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | W3C Compositing and Blending Level 1 section 10.1.9 | formula |
| blend_vLit.psd | `vLit` | vivid light: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | needs a Photoshop reference | needs a Photoshop reference |
| blend_lLit.psd | `lLit` | linear light: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | published formula: Wikipedia 'Blend modes' (descriptive, not Adobe's) | formula |
| blend_pLit.psd | `pLit` | pin light: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | needs a Photoshop reference | needs a Photoshop reference |
| blend_hMix.psd | `hMix` | hard mix: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | needs a Photoshop reference | needs a Photoshop reference |
| blend_diff.psd | `diff` | difference: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | W3C Compositing and Blending Level 1 section 10.1.11 | formula |
| blend_smud.psd | `smud` | exclusion: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | W3C Compositing and Blending Level 1 section 10.1.12 (Photoshop key smud) | formula |
| blend_fsub.psd | `fsub` | subtract: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | needs a Photoshop reference | needs a Photoshop reference |
| blend_fdiv.psd | `fdiv` | divide: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | published formula: Wikipedia 'Blend modes' (descriptive, not Adobe's) | formula |
| blend_hue.psd | `hue ` | hue: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | W3C Compositing and Blending Level 1 section 10.2 | formula |
| blend_sat.psd | `sat ` | saturation: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | W3C Compositing and Blending Level 1 section 10.2 | formula |
| blend_colr.psd | `colr` | color: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | W3C Compositing and Blending Level 1 section 10.2 | formula |
| blend_lum.psd | `lum ` | luminosity: bottom horizontal ramp, top vertical ramp in three bands (100 %, 50 % opacity, 50 % fill) | W3C Compositing and Blending Level 1 section 10.2 | formula |
| blend_pass_group.psd | `pass` | pass through: a group record (lsct, key pass) holding one normal layer over the bottom ramp | needs a Photoshop reference | needs a Photoshop reference |
| style_dropshadow.psd | `dsdw` | drop shadow: blur 8 px, intensity 0 %, angle 120, distance 6 px, black, multiply, 75 % | needs a Photoshop reference | needs a Photoshop reference |
| style_innershadow.psd | `isdw` | inner shadow: blur 8 px, intensity 0 %, angle 120, distance 6 px, black, multiply, 75 % | needs a Photoshop reference | needs a Photoshop reference |
| style_outerglow.psd | `oglw` | outer glow: blur 10 px, intensity 0 %, yellow, screen, 75 % | needs a Photoshop reference | needs a Photoshop reference |
| style_innerglow.psd | `iglw` | inner glow: blur 10 px, intensity 0 %, yellow, screen, 75 %, not inverted | needs a Photoshop reference | needs a Photoshop reference |
| style_bevel.psd | `bevl` | bevel and emboss: angle 120, depth 100, blur 5 px, white screen 75 % / black multiply 75 %, style code 1, up | needs a Photoshop reference | needs a Photoshop reference |
| style_coloroverlay.psd | `sofi` | colour overlay: blue, normal, 100 % | needs a Photoshop reference | needs a Photoshop reference |
| style_satin.psd | `ChFX` | satin: black multiply 50 %, angle 19, distance 11 px, size 14 px, inverted | needs a Photoshop reference | needs a Photoshop reference |
| style_gradientoverlay.psd | `GrFl` | gradient overlay: black to white linear, 90 degrees, normal, 100 % | needs a Photoshop reference | needs a Photoshop reference |
| style_patternoverlay.psd | `patternFill` | pattern overlay: a named pattern, normal, 100 % (no pattern is embedded) | needs a Photoshop reference | needs a Photoshop reference |
| style_stroke.psd | `FrFX` | stroke: 3 px, outside, red, normal, 100 % | needs a Photoshop reference | needs a Photoshop reference |

Notes per case:

- blend_norm.psd: Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_diss.psd: random per-pixel choice; no document gives Photoshop's pattern; merged image is flat mid-grey
- blend_dark.psd: Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_mul.psd: Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_idiv.psd: 50 % opacity band: as measured in Photoshop 2023 (24.2), not W3C's mixing.; Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_lbrn.psd: a + b - 1; clamp to 0 assumed; Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_dkCl.psd: no formula in a document read; Wikipedia names only darken; merged image is flat mid-grey
- blend_lite.psd: Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_scrn.psd: Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_div.psd: 50 % opacity band: as measured in Photoshop 2023 (24.2), not W3C's mixing.; Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_lddg.psd: a + b; clamp to 1 assumed; Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_lgCl.psd: no formula in a document read; Wikipedia names only lighten; merged image is flat mid-grey
- blend_over.psd: Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_sLit.psd: Wikipedia says Photoshop's soft light differs from the W3C formula for b <= 0.5 and a <= 0.25; the W3C formula is not taken as Photoshop's; merged image is flat mid-grey
- blend_hLit.psd: Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_vLit.psd: Wikipedia describes it in words only (dodge/burn about middle grey); merged image is flat mid-grey
- blend_lLit.psd: a + 2b - 1; clamp assumed; Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_pLit.psd: no formula in a document read; merged image is flat mid-grey
- blend_hMix.psd: no formula in a document read; merged image is flat mid-grey
- blend_diff.psd: 50 % opacity band: as measured in Photoshop 2023 (24.2), not W3C's mixing.; Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_smud.psd: Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_fsub.psd: Wikipedia's two descriptions of subtract disagree; merged image is flat mid-grey
- blend_fdiv.psd: a / b; ramps never reach 0 so b = 0 is not met; clamp to 1 assumed; Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_hue.psd: Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_sat.psd: Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_colr.psd: Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_lum.psd: Fill 50 % band: neither document defines fill, so the merged rows 42-63 are grey.
- blend_pass_group.psd: a group (lsct section divider) holding one normal layer; no document says what the merged image of a pass-through group is; merged image is flat mid-grey
- style_dropshadow.psd: one 32 x 32 square shape layer over a grey bottom layer; lrFX dsdw v2 (spec: Effects Layer); merged image grey
- style_innershadow.psd: one 32 x 32 square shape layer over a grey bottom layer; lrFX isdw v2; merged image grey
- style_outerglow.psd: one 32 x 32 square shape layer over a grey bottom layer; lrFX oglw v2; merged image grey
- style_innerglow.psd: one 32 x 32 square shape layer over a grey bottom layer; lrFX iglw v2; merged image grey
- style_bevel.psd: one 32 x 32 square shape layer over a grey bottom layer; lrFX bevl v2; merged image grey
- style_coloroverlay.psd: one 32 x 32 square shape layer over a grey bottom layer; lrFX sofi v2 (solid fill); merged image grey
- style_satin.psd: one 32 x 32 square shape layer over a grey bottom layer; lfx2 descriptor; key names NOT in the spec page, from memory; merged image grey
- style_gradientoverlay.psd: one 32 x 32 square shape layer over a grey bottom layer; lfx2 descriptor; key names NOT in the spec page, from memory; merged image grey
- style_patternoverlay.psd: one 32 x 32 square shape layer over a grey bottom layer; lfx2 descriptor; key names NOT in the spec page, from memory; merged image grey
- style_stroke.psd: one 32 x 32 square shape layer over a grey bottom layer; lfx2 descriptor; key names NOT in the spec page, from memory; merged image grey
