# Printable case for the controller

The controller is one build: a Raspberry Pi Zero 2 W and a small interface board in one printed case, connected to the Mitsubishi indoor unit's CN105 connector by a five-core cable and powered from it. The interface board is an ElectroCookie mini solderable breadboard carrying the buck converter, the level converter, the 1 kΩ resistor and the status LED (the MiniSplitPi circuit). A Pi Zero W has the same 65 × 30 mm board, mounting holes and 40-pin header, so it fits the same posts. The Pi needs its 40-pin header fitted; a plain Zero 2 W is sold without one.

Print **one base and one lid**. The walls have one opening, the slot the CN105 cable leaves through. There is no USB opening, because the installed controller takes its power from the indoor unit, and there is no switch or button anywhere. The lid is **closed**: one round opening of 8.0 mm straight above the status LED, seven vents over the Pi and four screw holes. Once it is on, no adult's finger can reach the powered board: besides the two 3.6 × 2.8 mm slots in the floor, which are for the cable tie and face the indoor unit, the only openings left are the 8 mm one over the LED, the vents over the Pi and the 5.4 mm cable slot above the cable, all narrower than an adult's fingertip; a small child's finger can pass the 8 mm opening, so keep the case out of children's reach. [Guide, page 6: print and prepare the case](../docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=6) · [Guide, page 14: assemble the case](../docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=14)

## What to print

| File | What it is |
| --- | --- |
| [`ac_control_case.3mf`](./output/case/ac_control_case.3mf) | Bambu Studio project with both parts on one plate. Print this. |
| [`case_base.stl`](./output/case/case_base.stl) | The base, floor down. |
| [`case_lid.stl`](./output/case/case_lid.stl) | The lid, outer face down. |
| [`case.blend`](./output/case/case.blend) | The assembled case in Blender, with wireframes of the Pi, the nominal mini board and the space the status LED takes at its soldered height. They are reference shapes only and are never exported. |

Open the 3MF **as a project**. Check the printer, nozzle, filament and plate against your own, then use **Slice plate** and look at the first layer in the preview before printing. The project is set up for a Bambu Lab H2C with a 0.4 mm nozzle, the 0.20 mm High Quality process, Generic PETG and the Textured PEI Plate: 2 walls, 15 % grid infill, no supports. Both parts print without supports; the section "Printing on a Bambu Lab H2C" below says how that was checked. In another slicer, print the base floor down and the lid outer face down **with supports off**: the only slopes are the tie groove's 45° ones under the floor, and support there would block the tie. The two parts lie 20 mm apart on the plate, so a brim, if you add one, does not join them.

Bambu Studio 02.09.02.62 estimates, for this project. The total estimate includes the printer's own start and end sequence; the parts alone take the time in the last column.

| Slice | Filament | Filament length | Total estimate | Printing the parts |
| --- | --- | --- | --- | --- |
| Whole plate, base and lid | 64.99 g | 21.27 m | 2 h 29 min | 2 h 24 min |
| Base alone | 47.65 g | 15.60 m | 1 h 57 min | 1 h 51 min |
| Lid alone | 17.37 g | 5.69 m | 38 min | 33 min |

The slicer reports no warnings and no supports for any of the three. These are the slicer's predictions; the case has not been printed yet.

**The assembled case**, seen from almost straight above, a little towards the closed wall in front of the Pi's sockets. The lid is screwed on: the seven vents lie over the Pi, at the bottom of the picture, and the round opening at the top lies over the board, straight above the status LED, which shows red through it. The LED is drawn at its soldered height, its rim 2 mm above the board: it sits low, its tip about 12.1 mm under the lid, so it shows only to a view that looks straight into the opening, as this one does. The four screw holes are in the corners.

![Headless Blender render of the closed case seen from almost straight above, with the seven vents at the bottom and the red status LED showing through the round opening at the top](./output/case/case-assembled.jpg)

**Both parts on the print plate**, placed as the 3MF places them, seen from beyond the cable slot's wall. The base, on the right, is open side up: the cable slot is in its near wall, and inside are the four lid-screw bosses in the corners, the four Pi posts, the two board posts with their pilot holes and the four corner rests. The lid, on the left, lies outer face down, so the picture shows its underside: the opening, the vents and the screw holes.

![Headless Blender render of the open base and the lid on a print plate, in print orientation](./output/case/case-plate.jpg)

Both pictures are headless Blender renders of the committed STLs, not screenshots of Bambu Studio or of the Blender window. `make case-pictures` rebuilds them (below).

## What the case carries

Positions are in mm from the centre of the case. +X is the end with the cable slot and −Y is the closed wall in front of the Pi's sockets.

- **Outside**: 84.0 × 82.0 mm, 38.0 mm high with the lid (base 35.6 mm, lid 2.4 mm), corners chamfered 3.6 mm. Walls 2.4 mm, floor 3.2 mm, inside 79.2 × 77.2 mm.
- **The Pi** sits on four posts at (±29.0, −10.0) and (±29.0, −33.0). Its 40-pin header is along the edge that faces the board, with pin 1 at the −X end (the microSD-card end) and the odd-numbered pins in the row nearer the middle of the Pi. Its micro-USB and mini-HDMI sockets face the closed wall: the Pi's edge is 2.1 mm from it, so about 1.1 mm is left in front of the sockets. Nothing is plugged into them while the controller is on the indoor unit.
- **The interface board** sits at Y = +17.0 on two screw posts under its 3.2 mm holes at (±20.32, 17.0), beside rows 1 and 17, and four plain rests under its 2.2 mm corner holes at (±22.225, 1.125) and (±22.225, 32.875). Row 1 is at the −X end and column A along the edge nearest the Pi. The posts are 7.8 mm tall above the floor, which leaves room for the header tails under the board (about 4.2 mm). The board's top is 12.6 mm above the print bed and 23.0 mm below the lid's underside.
- **The status LED** stands in holes H15 and H16, so its centre is at board (16.51, +8.89), which is case (16.51, 25.89). It is soldered low, with the underside of its rim 2 mm above the board. The MV5754A is at most 8.89 mm from the rim's underside to its tip (the datasheet's drawing; DigiKey's page gives the same height), so its tip is at most 23.49 mm above the print bed: 12.11 mm under the lid's underside and 14.51 mm under its outer face.
- **The lid** is a closed 2.4 mm plate on the base's rim. Its one opening is 8.0 mm across (narrower than an adult's fingertip), centred straight above the LED at (16.51, 25.89). From the middle of the LED's tip the opening's far edge is 15.4° off the lid's normal: the LED is seen by looking straight into the opening, within about 15°, not from the side. Its own beam is narrow (DigiKey gives a 24° viewing angle, the cone inside which it is at least half as bright as straight on): from the tip, that cone is about 3.1 mm in radius at the lid's outer face against the opening's 4.0 mm, so the brightest part of the beam passes through the opening; a diffused LED also gives some light outside it. Seven 2.3 × 19 mm vents lie over the Pi, at Y = −21.5. Four M2.5 × 8 mm screws fix it to the base at the corners.
- **Which way round the lid goes**: vents over the Pi, opening over the LED, and the face that lay on the print plate (textured, on the Textured PEI Plate) outside. The four screw holes also fit the lid turned half a turn or turned over, but then the opening lies over the Pi, or over the board's other end near rows 2 and 3, away from the LED. Lay the lid on and look straight into the opening before driving its screws: if you do not see the LED, the lid is turned round or upside down.

## The cable slot and the floor tie

The five-core cable (Tensility 30-01283, jacket 4.8 ± 0.3 mm) leaves through the +X wall, at the board's row-17 end.

- **Cable slot**: 5.4 mm wide, centred at Y = 4.0, from the inside of the wall to the outside. Its round bottom is 3.6 mm above the bed, 0.4 mm above the inside floor, and the slot is open at the rim, so the finished cable, its plug already crimped on, is laid in from above instead of being threaded through. The lid closes the top. The largest jacket (5.1 mm) drops in with 0.3 mm to spare and the smallest (4.5 mm) has 0.9 mm of play. Above the jacket the slot stays open up to the lid.
- **Floor tie**: two slots through the floor at X = 30.7, one on each side of the cable at Y = 4.0 ± 4.2. Each is 3.6 mm along the cable and 2.8 mm across it. Between their inner edges is 5.6 mm of floor for the jacket to lie on, 0.25 mm more on each side than the largest jacket. Under the floor, a groove runs from the outer end of one slot to the outer end of the other (11.2 mm). At the bed it is 3.6 mm wide, as wide as the slots along the cable; its sides rise straight for 0.75 mm, then slope in at 45° to a flat top 0.4 mm wide, 2.35 mm above the bed, which leaves 0.85 mm of floor above it. A flat ceiling as wide as the tie would need support material under it when printed; 45° slopes and a 0.4 mm top do not.
- **The tie**: one cable tie **no wider than 2.5 mm** (about 1.1 mm thick). It passes each slot with 1.1 mm to spare along the cable and 1.7 mm across it. Pulled up into the groove, it rests with its two edges on the slopes 1.3 mm above the bed, so it stays about 0.2 mm inside the bottom face and the case still sits flat. The loop round the jacket and the floor under it takes about 25 mm of tie (22 mm round the inside of the loop for a 4.8 mm jacket), so any 2.5 mm tie of 100 mm (4 in) or longer leaves plenty to pull on.
- **Where it is**: the slots start 3.5 mm past the board's row-17 end (the board ends at X = 25.4), so the tie is reached from above, and they end 7.1 mm short of the +X wall's inside face. They are 3.9 mm from the nearest board rest, at (22.225, 1.125), 5.65 mm from the nearest Pi post, at (29.0, −10.0) and 4.9 mm from the Pi's edge.

**Fitting the tie.** Thread it before the case is fixed to the unit, with the base lifted off the table, because the groove is open underneath. Push the tail down through the slot farther from the Pi, along the groove and up through the slot nearer the Pi, and leave the loop open; the head stays inside the case on the side away from the Pi. Lay the jacket into the wall slot and across the floor between the two tie slots, with the jacket's end just inside the tie (guide page 12, solder the five cable cores, gives the strip lengths). Bring the tail over the jacket into the head, pull it tight so that the head sits on top of the jacket or beside it, away from the Pi, and cut the tail off flush. A pull on the cable is then taken by the tie and the slot rather than by the solder joints on the board. [Guide, page 12: solder the five cable cores](../docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=12)

## The ten holes to tap, and the screws

Every screw goes into a 2.1 mm blind pilot hole printed in a post or boss. Tap all ten for M2.5 in the empty base, before anything is fitted, and blow the chips out. No pilot goes through the bottom.

Check the print first, where PETG goes wrong most often. Push a 2.5 mm cable tie down one floor slot, along the groove underneath and up the other slot, and pull it out again: the groove's 0.4 mm top is the only place printed over air, so it may sag or string. Cut away any PETG strings there, in the vents and in the lid's opening. Check with the calipers' depth rod that each pilot is open to the depth in the table below; printed holes come out a little small (the preset's `xy_hole_compensation` is 0), so the tap does the rest. [Guide, page 6: print and prepare the case](../docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=6)

| Holes | Where | Post or boss | Pilot depth | Screw |
| --- | --- | --- | --- | --- |
| 4, lid | Corners, at (±37.0, ±36.4) | 7.0 mm bosses up to the rim | 7.5 mm | M2.5 × 8 mm |
| 4, Pi | (±29.0, −10.0) and (±29.0, −33.0) | 5.5 mm posts, 4.6 mm above the floor | 5.4 mm | M2.5 × 6 mm |
| 2, board | (±20.32, 17.0) | 5.5 mm posts, 7.8 mm above the floor | 5.4 mm | M2.5 × 6 mm |

That makes **six M2.5 × 6 mm** screws (four for the Pi, two for the board) and **four M2.5 × 8 mm** screws (lid). An 8 mm screw through the 2.4 mm lid ends 1.9 mm above the bottom of its pilot, and a 6 mm screw through the 1.6 mm board ends 1.0 mm above the bottom of its pilot. Start each screw by hand, and stop when it is snug. The four corner rests have no hole and take no screw: the board's 2.2 mm corner holes are too small for M2.5. [Guide, page 6: print and prepare the case](../docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=6)

## Check a real ElectroCookie mini before printing

Only the ElectroCookie **mini** fits: 50.8 × 38.1 mm, 17 rows, columns A–E and F–J, no power rails. It comes in a minis-only six-pack ([Amazon ASIN B081MSKJJX](https://www.amazon.com/dp/B081MSKJJX)) and as the one mini in the mixed "5 Pack + 1 Mini" set ([ASIN B07ZYNWJ1S](https://www.amazon.com/dp/B07ZYNWJ1S)), whose larger boards do not fit.

The base is drawn from the nominal values in ElectroCookie's dimension drawing and listing; nobody has measured a real board for this project yet. For a quick check, print guide page 5 (check the bare board and its holes) at 100 % and lay the bare board on its actual-size drawing: every hole should line up. For the numbers, compare one board with the constants at the top of [`generate_case.py`](./generate_case.py) using calipers. For a hole spacing, measure from the far edge of one hole to the far edge of the other and subtract one hole diameter. Differences smaller than about 0.3 mm are taken up by the 0.7 mm clearance between an M2.5 screw and a 3.2 mm hole. [Guide, page 5: check the bare board and its holes, with the actual-size drawing](../docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=5)

| Measure on the real board | Constant | Nominal value | If it differs by more than about 0.3 mm |
| --- | --- | --- | --- |
| Length, from the row 1 end to the row 17 end | `MINI_LENGTH` | 50.8 mm (2.0 in) | Set the measured value. No printed feature moves; the constant draws the board in the Blender scene. The nominal board is 14.2 mm from each end wall. |
| Width, in the A-to-J direction | `MINI_WIDTH` | 38.1 mm (1.5 in) | Set the measured value. No printed feature moves. The nominal board is 4.45 mm from the Pi's edge and 2.55 mm from the back wall. |
| Thickness | `MINI_THICKNESS` | 1.6 mm, assumed because ElectroCookie states none | Set the measured value. No printed feature moves: the posts stay 7.8 mm tall, so the board's top, and the LED with it, rises or falls with its thickness. A 6 mm screw still reaches 4 mm into its post through a 2.0 mm board. |
| Centre to centre of the two 3.2 mm holes, beside rows 1 and 17 | `MINI_CENTER_HOLE_SPAN` | 40.64 mm (1.6 in) | Set the measured value; the two screw posts move. A difference of more than 0.5 mm would put the holes away from rows 1 and 17, unlike the drawing: measure again before printing. |
| Diameter of those two holes | `MINI_CENTER_HOLE_DIAMETER` | 3.2 mm | The two M2.5 screws must pass freely. The constant only draws the Blender reference. |
| Centre to centre of the 2.2 mm corner holes, from the row 1 end to the row 17 end | `MINI_CORNER_HOLE_SPAN_X` | 44.45 mm (1.75 in) | Set the measured value; the four corner rests move. The rests at the row-17 end are 3.9 mm from the floor tie, and `make all` fails if one comes within 1 mm of it. |
| Centre to centre of the corner holes, in the A-to-J direction | `MINI_CORNER_HOLE_SPAN_Y` | 31.75 mm (1.25 in) | Set the measured value; the four corner rests move. |
| Solder-hole pitch, along a row and across a half; centre distance of columns E and F | `MINI_PITCH`, `MINI_CENTRE_GAP` | 2.54 mm (0.1 in); 7.62 mm (0.3 in) | Set the measured values; the lid's opening moves with the LED's holes H15 and H16. The 8 mm opening shows the LED's 5.84 mm rim with about 1 mm to spare all round. |

The model also assumes that the hole pattern is centred on the outline, with each 3.2 mm hole's centre 5.08 mm from its short edge and 19.05 mm from both long edges. After changing a constant, set the same value in the matching field of `MINI_BOARD` near the top of [`generate_guide_pdf.py`](../docs/hardware/generate_guide_pdf.py), which draws the guide's board pages. Then run `make pdf-guide`, `make bambu-project`, `make case-pictures`, `make printability` and `make all`, and print from the rebuilt project.

## Assembly facts

Assemble the case once the board is soldered, the cable's cores are soldered to it and the twelve meter checks on guide page 13 (meter checks before any power) have passed. Guide page 14 (assemble the case) shows every assembly step, and guide page 20 (plug the wires onto the Pi and check three pins) shows the Pi's header enlarged with the seven pins marked. [Guide, page 13: meter checks before any power](../docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=13) · [Guide, page 14: assemble the case](../docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=14) · [Guide, page 20: plug the wires onto the Pi and check three pins](../docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=20)

**The lid goes on last.** Once it is on, it covers every hole the readings use. So every power-on, check and reading is made with the lid off and the case resting flat on something that does not conduct, such as a cardboard box, and the lid is screwed on only after the readings with the Pi running, with the Pi shut down and the breaker off.

1. Tap the ten pilot holes in the empty base (above).
2. With its microSD card in (guide page 4, set the Pi up on the desk), put the Pi on its four posts, sockets towards the closed wall and header towards the board. Four M2.5 × 6 mm screws.
3. Put the board, parts up, on its two posts and four rests: row 1 at the −X end, column A along the edge nearest the Pi. Two M2.5 × 6 mm screws through the 3.2 mm holes beside rows 1 and 17. Lay the cable in the wall slot and close the floor tie round its jacket (above).
4. The seven wires from the board stay off the Pi's header for now, each female end taped, and the lid stays off: the first power at the indoor unit is made without the Pi (guide page 19, plug in and test first power). With the cable still unplugged, do meter checks K1, K2, K3, K4, K6, K7 and K11 again (guide page 13): bending the cores and driving the screws can make a bridge or break a joint.
5. Before connecting the cable to the unit, complete the [isolated bench tests and inline fuse checks](../docs/hardware/cn105-wiring.md#protecting-the-indoor-board). Fit the qualified F1 holder in the red lead near the plug, clear of the case. With F1 fitted and tested, remove the bench gear and tape the seven wires off the Pi again. Test the fused controller at the indoor unit without the Pi.
6. After that first power, with the breaker off again and a note taped over it so that nobody else switches it on (guide page 20, plug the wires onto the Pi and check three pins), push the seven wires onto the Pi's pins 1 (purple), 4 (orange), 6 (black), 8 (blue), 9 (brown), 10 (green) and 11 (grey) as guide page 20's enlarged header drawing shows, and check each colour against the table right beside it. Then, breaker still off and lid still off, make three continuity checks that the power wires sit on the right pins: A11 (the Pi's 5 V strip) to Pi pin 2 beeps (pins 2 and 4 are both 5 V); A5 (3.3 V strip) to Pi pin 17 beeps (pins 1 and 17 are both 3.3 V); A10 (ground strip) to Pi pin 14 beeps (ground). Pins 2, 14 and 17 carry no wire, so the probe reaches them. The buck's 5 V on any pin other than a 5 V pin destroys the Pi. Keep the wires clear of the vents and of the rim, where the lid will sit.
7. With the breaker still off, set up the WebUI host; then take the note off the breaker, power on, commission the controller and take the two readings with the Pi running, lid still off, the case resting flat on the cardboard box beside the unit, each with the probes placed while the breaker is off and a helper at the breaker and the WebUI (guide page 21, commission, then close the lid and fix the case).
8. Then shut the Pi down, switch the breaker off, put the note back on it and lay the lid on, the face printed on the plate outside (vents over the Pi, opening over the LED); look straight into the opening for the LED before you screw the lid on with four M2.5 × 8 mm screws. Fix the case to the unit with its cable slot facing down, take the note off and switch the breaker on again (guide page 21, commission, then close the lid and fix the case).
8. Any measurement after that: shut the Pi down, switch the breaker off, tape the note over it, wait five minutes and take the lid off. Place the probes while the breaker is off; a helper takes the note off and switches it on while you hold them still, and shuts the Pi down and switches the breaker off again before a tip moves. Only the probes touch the board (safety rule 3). To close up: Pi shut down, breaker off, note back on it; screw the lid on, then take the note off and switch the breaker on.

## Fixing the case to the indoor unit

MiniSplitPi fixed its enclosure to the **outside** of the MSZ-GE indoor unit with removable poster strips, on the side of the unit in the photograph at the top of its write-up and underneath it in the one captioned "Below-mounted MiniSplitPi". Do the same on the side of the indoor unit: the base's bottom is flat, so fix it with removable adhesive mounting strips. The closed lid is why the case may go in this place: once it is on, no adult's finger can reach the powered board and nothing can drop onto it, and the only openings left are the 8 mm one over the LED, the vents over the Pi and the 5.4 mm cable slot above the cable. Push nothing through those openings and keep the case out of children's reach: whether CN105 is isolated from the mains is not documented (safety rule 3). Fix the case with its cable slot facing down, so that the cable hangs below it and drips run off the cable before they reach the slot; the lid faces out. Under a wall unit are its outlet and vanes, whose cold air and drips can still reach the vents and the opening, so the side of the unit is the place. Fix it with the Pi shut down, the breaker off and the lid on (guide page 21, commission, then close the lid and fix the case), without pulling on the cable or the plug, and choose the place before the cable is measured (guide page 10, measure the run and mark cavity 1). [MiniSplitPi's write-up](https://www.zakon.org/robert/projects/MiniSplitPi/) · [archived copy](https://web.archive.org/web/20251001223937/https://www.zakon.org/robert/projects/MiniSplitPi/)

- Put the strips on the flat part of the bottom, away from the tie groove at the cable-slot end.
- Choose a place the cable reaches from CN105 with some slack, where the case is clear of the air outlet and the vanes, does not stop the front panel from opening, and leaves the filters and the unit's own controls reachable.
- Switch off the breaker that feeds the indoor unit (often the outdoor unit's) and wait five minutes before you open it, plug the cable into CN105 or pull it out. Route the cable out through an existing gap in the casing (never cut it) so that the panel closes without pinching it, clear of the fan, the vanes and the coil, and away from the terminal block and the power cord (do not bundle it with them). MiniSplitPi does not say how its cable left the unit's cover. [Guide, page 19: plug in and test first power](../docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=19)
- While the controller is on the unit, connect nothing else to the Pi: no USB, no HDMI, no keyboard. The closed walls keep its sockets covered.

## Printing on a Bambu Lab H2C

Both parts are checked three ways against the H2C with its 0.4 mm nozzle, in PETG. None of this has been printed: it shows what the geometry and the slicer say, not how a real print comes out.

**The build volume**, from Bambu Studio 02.09.02.62's own machine preset `Bambu Lab H2C 0.4 nozzle` (`BambuStudio.app/Contents/Resources/profiles/BBL/machine/`, with the `fdm_bbl_3dp_002_common` preset it inherits): `printable_area` 330 × 320 mm and `printable_height` 325 mm, but each nozzle reaches less (`extruder_printable_area` X 0–325 and 25–330 mm, Y 0–320 mm; `extruder_printable_height` 320 and 325 mm). The check uses what both nozzles reach: X 25–325, Y 0–320, 320 mm high. On the project's plate the base lies at X 133–217, Y 161–243 and the lid at X 133–217, Y 59–141, so either nozzle can print both. Bambu Studio's own arrangement put them only 2 mm apart, so a brim added in Studio would have joined them: [`export_bambu_project.py`](./export_bambu_project.py) moves the lid to leave 20 mm (`PLATE_GAP`) and has Studio redraw the project's plate pictures.

**The geometry** (`make printability`, [`check_printability.py`](./check_printability.py), standard library only). It reads both committed STLs, places each as the project does (base floor down, lid outer face down, both untilted on the bed) and lists every face that looks down and is not on the bed:

| Part | Faces that look down, off the bed | Angle from the horizontal | Unsupported span |
| --- | --- | --- | --- |
| Base | The tie groove's two slopes, each 1.6 × 5.6 mm, from 0.75 to 2.35 mm above the bed | 45° | none: 45° prints without support |
| Base | The tie groove's flat top, 0.4 × 5.6 mm, 2.35 mm above the bed | 0° | a 0.4 mm bridge between the two slopes |
| Lid | none: it is a plate with straight-through holes, lying on its outer face | | |

Nothing is flatter than 45° from the horizontal except that 0.4 mm bridge, so neither part needs support. A few needle-thin triangles that Blender's booleans leave along the groove's ends (under 0.001 mm² in all) are listed as slivers. The thinnest wall is 0.85 mm, the floor above the groove's top; the thinnest upright wall is 1.70 mm, a Pi post around its pilot hole; the lid is 2.4 mm everywhere. The smallest gap is the 2.1 mm pilot hole (2.10 mm across the flats of its 48-sided outline) in the base and a 2.3 mm vent in the lid. The 0.4 mm nozzle lays 0.42 mm lines, so every wall and gap is at least twice a line wide. It also looks for points that hang in the air, which no slope angle shows: a lowest point of a part above the bed, alone or along a level edge or face, with only downward-facing or upright faces round it and nothing lower beside it, such as the tip of a body floating over the plate or the bottom edge of a ridge hanging from a roof. Neither part has one: the groove's slopes meet upright sides that reach the bed. The checker fails a part that does not fit, a face flatter than 45° that is not a bridge of 5 mm or less, a point that hangs in the air, or a wall or gap narrower than one line; `tests/test_case.py` shows it failing made-up shapes of each kind. It reads the STLs, and `tests/test_case.py` checks that the project's own meshes, placed by their component and build-item transforms, are those STLs triangle for triangle where the checker places them.

**The slicer** (`make slice-check`, [`slice_project.py`](./slice_project.py), macOS with Bambu Studio installed). It slices the committed project with Bambu Studio's command line in a scratch folder and reads the result file and the G-code:

| Slice | Result | Support material |
| --- | --- | --- |
| As shipped, supports off | return code 0, no warning | none |
| Supports on, tree (auto), the preset's 30° threshold | return code 0, no warning | none |
| Supports on, normal (auto), the preset's 30° threshold | return code 0, no warning | none |
| Supports on, normal (auto), 45° threshold (stricter than the preset, for information) | return code 0, no warning | 14.2 mm of filament in the tie groove, because Studio supports faces at its threshold angle and the slopes are drawn at exactly 45° |

The G-code's own feature labels for the shipped slice: no support of any kind; "Overhang wall" 0.0 mm of filament; "Bridge" 1428 mm of filament, of which 1.1 mm is the first layer over the groove's 0.4 mm top (at Z 2.6) and the rest are internal bridges the slicer lays over its own sparse infill inside the lid, the base's floor and the lid-screw bosses (at Z 1.4, 2.2 and 27.0), not over air. Studio's log prints three "Invalid T command" lines (T1001, T65535, T65279) for every slice: they come from the H2C machine preset's own start and end G-code, not from the case.

**The project file** names system presets that ship with Bambu Studio 02.09.02.62: printer `Bambu Lab H2C 0.4 nozzle` (two 0.4 mm nozzles), process `0.20mm High Quality @BBL H2C`, filament `Generic PETG @BBL H2C 0.4 nozzle` (PETG) and the Textured PEI Plate, which the H2C's machine model names as its default plate and for which the filament gives a 70 °C bed. Supports are off. Both parts are on its one plate, as above. `AGPL-3.0.txt` in this folder is the licence of Bambu Studio's presets inside that project file, and of nothing else; the case itself is under the project's MIT licence.

**What changed to pass.** The first slice with supports switched on put support material into the tie groove under the floor: tree supports 10.5 mm of filament, normal supports 8.6 mm, under its flat 3.6 mm wide, 1.4 mm deep ceiling. The groove now has 45° slopes and a 0.4 mm top instead (above); the slots, the floor inside the case, the groove's footprint under the base and everything else are unchanged. The lid's closed plate needed no change.

**What none of this proves.** Nothing has been printed. The slicer's figures are estimates; the fit of the posts, the pilot holes, the cable slot, the floor tie and the tie in its groove, the LED under its opening and the lid on the base come from drawings and nominal sizes.

## What is not proven

The case has not been printed. The fit of the posts, the pilot holes, the cable slot and the floor tie with the real 30-01283 cable, the clearance in front of the Pi's sockets, and the LED's place under the lid's opening come from drawings and nominal sizes, not from parts. No ElectroCookie mini has been measured against the model. The filament and time figures are Bambu Studio's estimates. Nothing in this project has been built or powered yet.

## Rebuilding the files

`make case` rebuilds `case_base.stl`, `case_lid.stl` and `case.blend` with headless Blender (`BLENDER_BIN` in the Makefile), and `make bambu-project` then rebuilds `ac_control_case.3mf` with the Bambu Studio application on macOS. `make case-pictures` renders the two pictures above from the committed STLs and project with [`render_pictures.py`](./render_pictures.py), in Blender's Workbench engine and with no metadata stamp. `make printability` and `make slice-check` run the two checks above. Both STLs and both pictures rebuild byte for byte. The `.blend` and the 3MF change on every run (dates and identifiers), so commit them only when the geometry changed. Bambu Studio's command line leaves a `result.json` file behind, so run it from a scratch folder when you slice from the command line; `make slice-check` does that itself.

`case.blend` carries no home folder's path. Blender's factory start-up file has a File Browser in its Shading workspace, and Blender fills that browser's folder from the `HOME` variable while it loads the file; `--factory-startup` does not change that. So the generators' shared `clear_scene()` sets `HOME` to `/` while Blender reloads its factory start-up file, and `tests/test_case.py` fails if any committed `.blend`, 3MF, STL or picture contains `/Users/` or `/home/`.

## The helpers in `generate_shell.py`

[`generate_shell.py`](./generate_shell.py) holds the Blender mesh helpers that `generate_case.py` and `render_pictures.py` import. It was first written for an earlier enclosure for the Pi alone, which this project no longer ships; run on its own, it still draws that shell into `enclosure/output/`. Do not print it: it has no room for the interface board and its lid still has a switch pocket.
