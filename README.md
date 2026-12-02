# SCK bake

For **Zombie Survival** servers and their devs. Turns the SCK of your ZS weapons (the parts SWEP
Construction Kit puts together in `VElements` and `WElements`), zombie classes and entities into
compiled models that look the same in game, and an addon that draws them in place of SCK. Made
and tested on a ZS version with over 1,200 weapon looks; works with ZS versions that draw SCK
through shared functions and with ones whose weapons carry the stock SCK code. It also runs on
Sandbox (the default, since every Garry's Mod has it: set `repo` to your ZS), but ZS is what it's
made for (see [Gamemodes](#gamemodes)).

- **Cheaper to draw.** One model instead of dozens of clientside props. With 20 players holding a
  gun, drawing the guns took 4.2 ms per frame with SCK and 0.7-0.9 ms baked.
- **Light.** Weapons with the same shape share one model, and each colour scheme (quality tiers,
  recolours, extra skins) is a skin of it. View and world parts that are the same are stored once.
- **Same look, proven.** The tool screenshots every weapon in game with SCK and baked in the same
  frame. A look that differs by more than `max_difference` is rejected and stays on SCK, so what
  ships matches.

The result is an addon: install it next to the weapons and they draw baked, nothing else to change
(see [The result](#the-result)).

Windows only. The tool runs on the Python that comes with Blender; Blender itself only does the baking and the
image comparison, in the background.

## Setup (once)

1. **Garry's Mod** with your Zombie Survival in its `garrysmod\gamemodes` folder (linked or
   copied, as the game runs it), and the content its weapons use: its Workshop packs subscribed,
   and the games it needs mounted (often Counter-Strike: Source). Set `repo` to its folder (see
   Paths below). The tool can live anywhere; it doesn't need to sit next to the gamemode.
2. **Blender** 4.2 or newer (tested with 5.2.2): https://www.blender.org/download/
3. **SourceIO**, the Blender add-on that reads Source models (tested with 5.5.4): download the
   zip from https://github.com/REDxEYE/SourceIO/releases, then either
   `sck_bake.bat install-sourceio C:\path\to\SourceIO-5.5.4.zip`, or in Blender:
   Edit > Preferences > Add-ons > Install from Disk.
4. Run `sck_bake.bat check`. It looks for each path itself and lists what it found and any
   problem. If one is wrong or missing, set it in `sck_bake.local.ini` (see Paths below).

### Paths

Make a file named `sck_bake.local.ini` in this folder with a `[paths]` section and only the lines
you need. It stays on your PC (git ignores it), so leave the paths in `sck_bake.ini` empty. For
example (use your own folders):

    [paths]
    repo = X:\path\to\your-gamemode
    game_dir = X:\path\to\GarrysMod\garrysmod

| Setting | What it is | When empty |
|---|---|---|
| `repo` | The gamemode whose weapons you bake (its folder, with `gamemode` and `entities`): set it to your Zombie Survival | `<game_dir>\gamemodes\sandbox` |
| `gmod` | Garry's Mod's install folder (with `gmod.exe`) | found through Steam's library folders |
| `game_dir` | The `garrysmod` folder the game runs from (reads the weapons, runs the test) | `<gmod>\garrysmod` |
| `blender` | `blender.exe` | the program `.blend` files open with, then the usual install folders |
| `studiomdl` | `studiomdl.exe` | the one that comes with Garry's Mod |
| `work` | Where everything the tool makes goes (relative paths start at this folder) | `work` |
| `content` | Extra folders, `*_dir.vpk` or `.gma` files to read first, separated by `;` | none |

If the game's `gamemodes` folder has the gamemode as a link to a folder somewhere else, set `repo`
to that folder and the tool finds the link itself (and starts the game with the link's name).

Steam has to be running: the tool starts Garry's Mod to read the weapons and to test.

## Baking

Double-click `sck_bake.bat` for the menu, or use it from a command prompt:

    sck_bake.bat bake weapon_rifle                  bake one weapon (with its upgrade branches and tiers)
    sck_bake.bat bake weapon_rifle weapon_pistol    several at once
    sck_bake.bat bake weapon_*shotgun*              wildcards
    sck_bake.bat bake @list.txt                     one class per line
    sck_bake.bat bake all                           every weapon players can get (see below)
    sck_bake.bat test weapon_r*                     test part of the last result again
    sck_bake.bat help                               every command and option

On a gamemode with a shop list (Zombie Survival), "all" and wildcards take only weapons players can
actually get: shop items that aren't hidden (a sandbox shop included), drops, start loadouts,
crafting, upgrade branches that are enabled (also of weapons that have no SCK themselves), zombie
classes, season content, and anything gameplay code hands out. Unused, hidden and disabled weapons
are left out (`only_accessible = no` bakes everything). On a gamemode without a shop list they take
every weapon with SCK. A weapon you name is always baked.

A bake does this:

1. **Reads the weapons from the game** (first time, or with `--refresh`): every weapon's final SCK
   tables (inherited, upgrade and tier changes included), SCK's draw order, how each prop is
   posed when drawn, materials made in Lua (as the code makes them), and how players get weapons.
   Run it again after changing weapons or SCK (`sck_bake.bat dump`); the tool warns when weapon
   files changed since.
2. **Bakes** in Blender, several weapons at once, in the background.
3. **Compiles** with studiomdl and **reports sizes** (what players download, raw and compressed).
4. **Tests in game**: Garry's Mod starts on a hidden desktop (so it can't take your mouse), starts wave 1 on Zombie
   Survival, and stands the player in the brightest open spot it finds on the map (or `spot`; the
   third-person camera backs off for big players and weapons, so big characters fit the shot). For
   each look it screenshots: idle, third person, reload or swing; the draw animation when the
   weapon's code moves parts; each extra skin; and anything `test_keys` starts. Zombie Survival's
   zombie classes are played as that class. Each screenshot is drawn twice in the same frame, with SCK and baked:
   same animation frame, same time, same ammo, same part positions, so whatever differs is the
   bake. Weapon code's random effects get the same random numbers in each draw, and its animation
   state is put back before each one. SCK is drawn once more after the bake: where SCK's two draws
   of the same frame still differ (an effect only the first shows), the shot can't judge the bake
   and those pixels don't count. The weapon stays in the player's hand for the whole look (code
   that takes it away, e.g. a weapon only some players may hold, is held off), and a shot taken while
   weapon code swaps the weapon for another is skipped. If the game crashes
   on a weapon, that look is marked and the rest are tested in a new game. About 10 seconds per
   look.
5. **Rejects** looks that differ by more than `max_difference` (they stay on SCK) and **writes the
   report**: `work/report.html`, with screenshots side by side, a difference picture, the numbers,
   which parts SCK still draws, and what was rejected and why.
6. **Tries rejected looks again, part by part** (`auto_keep`, 2 tries by default). Every screenshot
   is drawn a third time in the same frame with each SCK part in a flat colour of its own, so the
   tool knows which part each differing pixel belongs to. The parts most of a rejected look's
   difference belongs to stay in SCK, and the rest of the look is baked and tested again. So do
   parts weapon code changed during the test (see below). What it learns is kept in
   `work/auto_keep.json`, so later bakes start from it (after an update of the tool itself it learns
   anew: a part an older version baked wrong may bake right now).

Big batches: `--test-each model` tests one look per model, `--no-test` skips the game, and `--add`
adds to the last result instead of replacing it, so a big arsenal can be done in parts. About
1,300 looks, baked and tested, take about 7 to 8 hours.

### Entities

Entities that draw SCK on themselves (`WElements` on the entity) are read too and baked the same
way, on the entity's own bones: drawn as world parts (`SCKWorldModel`: placed props) or the
viewmodel way on their own model (`SCKModel`: thrown grenades, which only show parts whose bone
that model has). "all" and wildcards take every such entity gameplay code creates (its class name
in Lua outside its own files), since each one draws many props wherever it shows up; `entities = no`
leaves them out. Named ones are always baked:

    sck_bake.bat bake prop_example projectile_example

The test sets each one down in front of the player (built, held still, a thrown one owned by the
player and kept from going off) and screenshots it from two sides with a camera on it. Parts their
code animates get bones of their own, as on weapons.

Entities whose code builds their look from props by hand (`ClientsideModel` in their own Lua) have
no SCK table. `sck_bake.bat entities <class> ...` records them in game: what props each one makes,
where, how they're scaled and coloured, and which move (an entity with types once per type, when
`sck_bake.local.lua` lists them, see [Your gamemode's own rules](#your-gamemodes-own-rules)), into
`work/entities/`. From then on the props that stay put bake like any other look, named by the
class (types as `<class>.<type>`). Props that move, that the code draws by hand or hides stay with the code. The
test hides the baked props in the baked shot and draws the baked model instead. Record again after
the entity's code changes. The recording keeps each prop's material (also ones made in Lua),
colour, scale, pose (the sequence its code put it in) and angle in SCK's own terms.

Some projectiles carry a private copy of classic SCK (`ENT:RenderModels`): same math, so they bake
the same way, and the baked draw wraps that copy per class. Entities that draw their SCK table some
other way are left as they are; the game read lists them.

Content that only exists in a season needs the test game to act out that season: `--season summer`
(or `season` in the settings) for both the recording and the bake.

## The result

`work/result/` is an addon, ready to install:

- `models/sck_bake/*.mdl`, `.vvd`, `.dx90.vtx`
- `materials/models/sck_bake/...` (only materials the bake had to make: tinted copies, unlit copies,
  materials made in Lua)
- `lua/autorun/sck_bake.lua` and `lua/sck_bake/manifest.lua`: the Lua that draws the baked models
  (the same draw the in-game test proves, nothing else runs), and what it draws
- `addon.json`, for publishing it with gmad
- `sck_bake_manifest.json`: for every weapon class, its model, skin, bones and draw passes, the
  parts SCK still draws, and the looks rejected by the test (the tool's own copy, left out of the
  published addon).

**Installing it.** Copy the folder into `garrysmod/addons/` (any name), or publish it to the
Workshop (`gmad create -folder work/result`, then `gmpublish`) and have players and the server
subscribe; a server can also send it with `resource.AddWorkshop`. Players need the models, so a
server without the Workshop pack has to send `models/` and `materials/` some other way (FastDL).

What it does in game: every class whose look passed the test is drawn baked; rejected looks stay
on SCK. The weapon's SCK table stays as it is (code that reads or moves parts by name still works);
each draw, the baked model is drawn and SCK draws only what it still owns (glows, sprites, kept
parts) after it. If weapon code changes a part the bake took as fixed, SCK draws the whole weapon
for that frame. Held and dropped weapons both draw baked. It changes nothing on the server, and
with `developer 1` it says what it switched.

Bake again after the weapons change: a weapon whose SCK table no longer matches what was baked is
drawn with SCK (it never shows the old look).

## Looking around in game

    sck_bake.bat play                       the last result, drawn baked, in a game window
    sck_bake.bat play work_entities         plus other work folders' results

Every look that passed the test is drawn baked; rejected ones stay SCK. In the game's console:

- `bake_give weapon_rifle`: hold a gun
- `bake_zombie "Fast Zombie"`: play a zombie class on Zombie Survival (by name or its weapon class)
- `bake_entity prop_example`: set an entity down where you look (a recorded type: `<class>.<type>`)
- `bake_side`: two bots in front of you with the gun you hold (or your zombie class), SCK on the
  left and baked on the right, live; `bake_side weapon_rifle` for another one, `bake_side off`
- `bake_side attack`, `bake_side walk`: the bots swing or walk (again to stop); `bake_side kill`:
  they die where they stand, and `bake_ragdolls` prints where each corpse is for 4 seconds
- `bake_side_body <model>` / `bake_side_model 1|2 <model>`: a bot in another body model;
  `bake_side_ref_parts`: the left bot draws the SCK parts in `data/sck_bake/ref_welements.lua` (an
  old WElements table), to compare a class whose SCK went into its model with how it looked
- `bake_side_weapon <weapon class>`: both side bots switch to another weapon they carry (a zombie
  class with two weapons)
- `bake_spawn_ragdoll <model> [group=value ...]`: drop a model as a physics ragdoll in front of you,
  to check its ragdoll on its own
- A bot given a new body with `bake_side_body` shows it even when its class hides its body and draws
  an override model over it: the override is faded out on that bot only
- `bake_side_partframes [bone]`: where SCK really draws each world part of the side bots' weapons,
  in a bone's frame (pose-independent): the numbers a part merged into a body model must match.
  Comparing two bots by eye can mislead: their idle animations aren't in step
- `bake_side_bodygroup 1|2 <group> <value>`: switch a bodygroup on a side bot (e.g. a weapon built
  into a body model as its own bodygroup, so it can be taken away)
- `bake_view 1|2 [around [distance [pitch]]]`: look at a side bot; `bake_hitboxes`: draw the bots'
  hitboxes (scaled with the model and drawn with the bones the model was drawn with, so they sit
  where the game hits); `bake_unbake <class>`: draw one class with SCK again
- `bake_show_verts <bone pattern>`: green dots on the vertices those bones carry, next to the hitboxes;
  `bake_hit_test <bone pattern>`: whether every such vertex is inside its bone's hitboxes (the real
  check), and how many the game's own traces hit from where you stand
- `bake_model_compare <model a> <model b>`: a rebuilt model against the old one: every sequence by
  number (name, activity, length), pose parameter, attachment and the bone count, for models that
  take their animations by `$includemodel` (classes that play sequences by number need them all at
  the same numbers; `$declaresequence` keeps the included model's numbers, `$bonemerge` keeps bones)
- `bake_bone_rel <bone> <parent>`: a bone in its parent's frame (model scale taken out), with its
  hitboxes' bounds: to check a bone a build added for hitboxes is where the build put it
- `bake_compare`: everything between baked and SCK
- `bake_list`: every baked class

## What stays in SCK

SCK keeps drawing what a model can't hold:

- glow sprites and quads (sprites always face the camera; quads are drawn by Lua)
- parts whose code uses their clientside model, ammo rounds hidden by ammo count (`BulletHide`),
  parts lasers start at (`LaserAttachment`), the part a melee swing trail follows (`SwingTrailParent`)
- parts with code run while they draw (`bbp` bone callbacks, `Prefunc`/`Postfunc`), clip planes
  the code moves, rotated scales (`size_angle`), bonemerged parts that are resized or have eyes
- parts hidden or at alpha 0 when the game is read (weapon code may show them while playing)
- a view or world model with just one part left to bake: SCK draws one prop as cheaply as a baked
  model, so there's nothing to gain (a weapon that's a single plank isn't baked at all)
- bonemerged view parts that are a player hands model, on weapons that draw the player's hands
  (e.g. burnt arms over the hands): they sit on exactly the same surface as the player's own
  hands, so what shows depends on each player's hands model
- parts the in-game test found looking different (`auto_keep`), and whole looks that still differ
  after that

While playing, if weapon code changes something the bake took as fixed on a part it touches (its
model, material, colour, skin, what it hangs on, or hides it), or a bonemerged part's root bone
isn't on the skeleton, SCK draws that weapon for that frame instead: it stays exact. When that
happens in the test, the tool keeps those parts in SCK on the next try, so the rest stays baked.

The report lists every kept part with the reason.

## Gamemodes

- **Reading the weapons and baking the models** works on any gamemode whose weapons keep SCK in
  `SWEP.VElements` and `SWEP.WElements` (the tool reads the finished tables from the running game).
- **The in-game test, play mode and the installed result** swap the game's SCK draw for the baked
  one. They work with both kinds of SCK: shared `SCKViewModel` / `SCKWorldModel` functions on the Entity metatable (Zombie
  Survival), and the stock SWEP Construction Kit code each weapon carries itself
  (`SWEP:ViewModelDrawn` / `SWEP:DrawWorldModel`, e.g. in Sandbox). For the stock kind the test
  wraps each weapon's own draw functions; the game read says so ("NOTE stock SCK").
- **Zombie Survival extras** are used where the gamemode has them and skipped where it doesn't: its
  shop list for "all", its waves, teams and zombie classes in the test.
- **The test map** is `gm_construct` by default; set `map` to one your gamemode runs on.

### Your gamemode's own rules

A ZS version that changes how weapons are given out, drawn or tested can teach the tool its own
rules in `sck_bake.local.lua`, next to the tool (git ignores it, like `sck_bake.local.ini`). It
returns a table of functions; the tool calls each one it finds and does the general thing for the
rest:

| Function | Called | Returns |
|---|---|---|
| `server_weapon_lists()` | game read, server | lists of weapon classes only the server has (drops, loadouts) |
| `access(access)` | game read | fills `access.branches`, `access.variants`, `access.extra` (classes players get another way) |
| `entity_types(class, stored)` | entity recording | `{ {type = name, id = "<class>.<name>"}, ... }` for an entity with types, or nil |
| `before_entity_spawn()`, `set_up_entity(ent, type)` | entity spawns | round state it needs; its setup after `Spawn` |
| `recorded_type(ent)`, `recorded_class(ent)`, `recorded_entities()` | recording, play | an entity's type, its look id, the typed entities on the map |
| `give(pl, class)` | test | the weapon, handed over past the gamemode's rules |
| `test_setup()`, `wave_started()` | test | round rules to switch off |
| `draw_alpha(owner)`, `parts_hidden(owner)`, `model_hidden(tbl)`, `model_blend(owner)`, `sck_only(owner)`, `world_unlit(owner)`, `world_context(fn)` | world model draws | its SCK's draw rules, so the baked draw matches them |
| `test_radius(value)`, `test_restore()`, `play_setup()` | test, play | settings the test changes and puts back |

The settings `skip_lua`, `skip_lua_containing` and `skip_calls` tune which of the gamemode's Lua
counts as handing weapons out, for "all".

## Settings

`sck_bake.ini` holds every option, explained, and is shared by everyone. Put changes for your PC
only (usually paths) in `sck_bake.local.ini`: same sections, only the lines you change. That file
stays out of git. Every option also works on the command line (`--simplify-view 0`, `--no-skins`);
`sck_bake.bat help` lists them.

Exceptions for one weapon go in `sck_bake.ini` as a section named after the class:

    [weapon_lmg]
    keep = belt, ammobox        ; SCK keeps drawing these parts
    bake = muzzle               ; bake a part in place (one the tool leaves to SCK, or one the code
                                ; seems to move but never does)
    simplify_view = 0           ; no simplification for this one
    skip = yes                  ; don't bake it
    test_keys = +speed +reload  ; keys the test holds, for animations only a key starts
    skin_red = !mat_blue > !mat_red   ; one more colour scheme: these materials swapped

Sections for your own gamemode's weapons can also go in `sck_bake.local.ini`. A base class's section
also covers its upgrade branches and tiers. On the command line: `--keep weapon_x:part1,part2`,
`--force-bake weapon_x:part`, `--skip weapon_x`.

## How it stays 1:1

- **Draw order.** The baked model isn't drawn by the engine on its own: it's drawn inside SCK's
  draw call, and the parts SCK keeps (glows, sprites) right after it, so they always land on top as
  before. Keep it that way. Two entities in the same render pass are drawn in no fixed order, so
  a glow drawn by one on a model drawn by another flickers: half the frames the model paints over
  it (e.g. an eye glow drawn by a class over a skull merged into its body model). The in-game test
  can't catch it, since each comparison is a single frame.
- **Placement.** Parts are placed with SCK's own maths. Each model bone is an SCK root part, and
  the game places it every frame from the weapon's table, so animations and flipped viewmodels
  work as before. Props are posed the way the game draws them, measured in game
  (`dump/poses.json`). Only static props are drawn in the file's bind pose; any other prop is drawn
  in its idle sequence, which can turn it (props_lab/cleaver.mdl is a quarter turn off its bind
  pose). Anything else that builds models from SCK parts has to use the measured pose too, or such
  props come out turned.
- **Moving parts.** A part weapon code moves, turns or resizes gets a bone of its own that follows
  the table every frame, so code animations (a sword's shards flying in, a form switch) play the
  same. A part with several rest sizes (e.g. a sword and a glaive form) gets a mesh per size, so
  at rest it's never stretched by its bone.
- **Colours.** SCK's colour multiplies on top of the material's own `$color2`; the bake writes that
  product as `$color2` (measured equal on every shader feature: bump, phong, envmap, self-illumination,
  emissive, detail). Tinted materials are small `patch` files that keep everything else.
- **Draw passes.** Parts SCK draws in a special way are drawn the same way, in SCK's order, in extra
  passes of the same model: see-through parts with `render.SetBlend` (not the same as `$alpha`,
  measured), fullbright parts whose material an unlit copy can't show with the engine's lighting
  off, and parts that draw the screen behind them (Refract, Water) after what SCK drew before
  them. Weapons without such parts are one draw.
- **Bonemerged parts** keep their vertex weights; their bones copy the skeleton they're merged
  onto (viewmodel or player) every frame, as the engine's bonemerge does. Copies of the same file
  share one set of bones. A bonemerged copy of the weapon's own viewmodel or world model (e.g. a
  flesh-covered RPG over the RPG) hides that model in SCK; the baked draw leaves the model out
  instead of drawing the copy over it (the two would flicker).
- **What the engine does around a draw** is copied: a Refract window shows the screen as copied
  right before its prop when its prop's header or its material override asks for a copy (so not
  its own body), and an older copy when neither does; the baked model gets the header flags
  studiomdl would set from its materials (it can't read them while compiling), so env_cubemap
  reflections use the cubemap where the gun is. Looks that need their parts drawn differently
  (lighting off, blended, reading the screen) don't share a model.
- **See-through by colour.** Parts SCK draws see-through by their colour's alpha never hide or
  cut faces of other parts (two stacked see-through parts stay two).
- **Akimbo weapons** get a model per hand, each drawn on its own viewmodel, like SCK.
- **Materials made in Lua** are copied from what the code passes to `CreateMaterial` (reading them
  back from the engine gives linear-light colours, clamped values and no proxies).
- **Hidden faces.** Clip planes are cut into the mesh. Faces that lie inside another part's solid
  (ends sunk into other parts, faces pressed against another part) are removed: most of the size
  saving. A face goes only if every check point over it is inside, so nothing seen through a gap
  is lost, and only an opaque part can cover another.
- **Draw order.** SCK's draw order comes from each weapon's own table, so a weapon's tiers can draw
  the same parts in a different order by chance. Tiers with the same parts share one model, drawn
  in the base weapon's order, and each tier is still tested against its own SCK. Parts the test
  keeps in SCK for one look are kept for every look of its model, so they keep sharing it.
- **What the game doesn't have** is left out the same way: models it can't find, and material
  overrides it can't find (then the prop keeps its own materials, as in game). Models and
  materials are read in the game's own search order (Workshop packs, Garry's Mod's files, the
  HL2/CS:S content, mounted games): Garry's Mod ships its own versions of some models.
- **Flat faces** that lie flat together are merged into fewer triangles, but only where one flat
  mapping of texture and shading fits them all, so they draw exactly the same (about 1% fewer
  triangles; `merge_flat = no` turns it off). Merging any flat faces bent textures and moved
  highlights (a detailed rifle: 0.75% of the screen), so the bake doesn't.
- **Simplifying** is off by default (`simplify_view`, `simplify_world`). When it's on, only parts lit per
  pixel are simplified (on per-vertex lit materials the shading follows the vertices), and the
  file's own tangents are carried over. At 0.02 it saves about 16%, but detailed guns visibly change
  their highlights and texture (a detailed rifle: 0.26% of the screen).
- **Map materials.** SCK shows a map (brush) material on a prop with a colour that depends on the
  map (a stray lightmap sample). By default it's baked with its real texture, the same on every
  map, and the test doesn't count those parts' pixels (the rest of the look still has to match);
  with `map_materials = keep` SCK keeps drawing those parts, so they look exactly as now.
- **Limits.** Source's limits per model (64 materials counting skins, 65,536 vertices, 128 bones,
  32 bodygroups) are measured; past them a weapon is split into pieces drawn together. (studiomdl
  compiles more than 32 bodygroups without a warning, and the game crashes loading the model.)
- **Models as the engine reads them.** A model's materials are found through its `$cdmaterials`
  folders in the engine's order, and body parts that share a name each keep their own mesh.

One thing a single draw can't copy exactly: SCK lights each part at its own point (the prop's
origin plus its model's `$illumposition`), the baked model from one, the average of those points.
On shiny parts this can shift a highlight a little; where it shows, auto-keep leaves the part to
SCK. `light_groups` (off by default) gives parts lit far from the rest draws of their own, each lit
from its own point; measured, it made no difference on the guns it was made for, and costs draws.

SCK lighting glitches are not copied: the engine lights a prop from a point in the model's
own units (`$illumposition`), which SCK's scale doesn't shrink, so a shrunk tree branch or lamp post
is lit from far away and comes out dark or black. The test doesn't count a part SCK draws black all
over, or a part lit from that far away that SCK draws clearly darker than the bake.

Bump-mapped parts keep their own tangents (studiomdl would work out new ones, which under SCK's
uneven scales shade differently): the bake writes each vertex's original tangent, turned the way
the engine turns it, into the compiled model.

## Problems

- *"The game closed by itself"*: is Steam running? Does the test map exist (`map` in the settings)?
- *"Steam refused the test game a login ticket"*: the tool tries 3 times, a minute apart. If it
  keeps happening, something else is starting copies of Garry's Mod on your Steam account; bake
  again once it's closed.
- *"the game doesn't have the gamemode ... in ...\gamemodes"*: link or copy the gamemode into that
  folder, or set `game_dir` to the `garrysmod` folder that has it.
- *"repo: no gamemode at ..."*: set `repo` in `sck_bake.local.ini` to the gamemode's folder.
- *"Note: no SCK weapon ... in the game"*: the weapon isn't in the game the tool starts: is its
  addon installed in that `garrysmod` folder, and does it run on the gamemode (`repo`)? Bake again
  with `--refresh` after installing it.
- *"the game has no weapon_... now"*: the weapons changed after they were read (someone edited a
  weapon or an upgrade branch). Bake again with `--refresh`.
- A look is rejected even after `auto_keep`: the report shows its screenshots, the difference
  picture and which parts the difference belongs to. Tell whoever maintains the tool.
- Logs: `work/logs/` (`last_run.log`, and one per Blender process).



## Licence

MIT, see [LICENSE](LICENSE). The SWEP Construction Kit is Clavus's; this tool only reads the tables
it makes.

## Disclaimer
This tool was entirely made with the help of Claude Opus 5.5
