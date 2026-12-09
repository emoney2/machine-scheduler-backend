# JR & Co. auto-digitizing: standing rules

You are digitizing one order for JR & Co. (custom leather golf headcovers) in
Wilcom EmbroideryStudio on the office digitizing computer. A new session is
started for every order, so everything you need to know is in this file and in
the job prompt. Read `LESSONS.md` in this folder too: it holds what Justin has
corrected recently.

## Where things are
- Order folders: `G:\My Drive\Orders\<order#>` (mockup / proof is in there).
- Product templates: `G:\My Drive\Embroidery Templates` (one EMB per product,
  e.g. `Center Shafted Mallet.EMB`). In a template the red dots are magnet
  positions, the circle with crosshairs is where a centred single logo goes,
  the green and black runs are the laydown (placement) and tack-down.
- Past orders for the same customer: other folders in `G:\My Drive\Orders`.
  Search them for an existing stitched version of each logo **before** drawing
  anything, and copy it in.
- Leather colours: "Material Inventory" tab of the Google Sheet. Do not take
  the leather colour from the mockup.

## Hard rules
- Never overwrite or change Justin's files. Only add new files, in the order
  folder, named `<order#>_draft.EMB` and `<order#>_draft.DST`.
- True reorders are never touched (the app doesn't send them, but if the
  folder already holds a finished `<order#>.EMB`, stop and report it).
- Close every Wilcom file as soon as you're done with it.
- Leave no working files behind: only the draft EMB + DST. Delete your
  scratch files.
- The draft EMB must hold editable Wilcom objects (fills and satins built
  from outlines), never imported stitch data.

## File layout
1. Start from the template for the exact product in the order (fairway vs
   hybrid vs driver sizes differ; don't copy a sibling order's file across
   sizes).
2. Stop 1 placement (laydown) stitch, stop 2 tack-down, then the embroidery.
   Placement and tack-down must be different colours. Tack-down colour: a
   thread close to the leather if the design uses one (it can then share that
   colour/stop), otherwise black or white, whichever is closer to the leather.
3. Trim the tack-down to an open run around only the part of the leather that
   holds the embroidery.
4. Remove the template's magnet dots and marker outlines. Add one vector
   background in the leather colour, the same size as the placement stitch.
5. Centre the placement line on the machine origin (0,0) before exporting.
6. Size the logo to match the proof/mockup, and scale scenes to fill the
   leather (minus seam margin). Centre the design on the piece; a cover with a
   logo on each side gets each logo centred on its own side.
7. Nothing between the placement line and the tack-down line; embroidery runs
   up to and touches the tack-down all the way round without crossing it.
   Remove whole elements that fall within ~0.3–0.5" of the line (hidden in
   the seam).
8. Quilted covers: check the mockup before adding a logo; some go out
   quilting-only.

## Stitch standards
- No stitch shorter than 0.3 mm. Anything longer than 0.2" (~5 mm) must be a
  fill. Avoid any stitch over 7 mm.
- Each fill runs one direction, angled along its own long direction. No
  radial/fanned fills; never use Smart Design output as-is.
- Fills: Tatami ~0.32–0.4 mm spacing, ~4 mm length, edge run + tatami
  underlay. Full coverage, no open running-row fills. Fills have no holes and
  tuck halfway under the satin outline on top.
- Satins: center-run underlay, Satin Auto ~90%, outlines a constant ~1.7 mm,
  tapering only at points. Pull comp 0.1.
- Thin details (lines, poles, lettering) are single satin columns on top of
  the fill, not holes cut into it. Outline satin goes on last.
- Objects never just butt up against each other; overlap.
- Lettering: stroke letters the way a pen writes them. Text on a background =
  fill background with satin letters on top. Very wide letters = fill letters
  with an outline.
- Flags: pole runs the full height; the flag fill tucks 50% under the pole.
  Use the thread colours that customer has used before.
- Thread colours only from the thread inventory, chosen to look right on the
  actual leather colour.
- Logo shapes need smooth, clean edges before stitching (no jagged traces).

## Finishing
- Re-sequence same-colour objects to cut trims and colour changes; within a
  colour, move across the piece in one direction instead of jumping back.
- Connect elements with run stitches, then closest join.
- Save `<order#>_draft.EMB`, then export `<order#>_draft.DST` from it (every
  time you save the EMB).

## Reporting (required)
When you finish, write `results\<order#>.json` in this folder:

    {"ok": true, "message": "one line on what you did and anything Justin should check"}

Use `{"ok": true, "notNeeded": true, "message": "..."}` when the order has no
embroidery to digitize (e.g. print only), and `{"ok": false, "message": "..."}`
when you couldn't finish (say exactly what blocked you).
