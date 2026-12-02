"""SCK bake: turns Zombie Survival's SCK weapons into compiled models that look the same in game
and draw much cheaper. Read README.md first.

Run it through sck_bake.bat: double-click for the menu, or `sck_bake.bat help` for the commands.
It runs inside Blender, which reads the original models (with the SourceIO add-on) and builds the
new ones. Garry's Mod is started to read the weapons and to compare SCK with the baked models.

The file has three parts: the tool you run (menu, commands, steps), the bake itself (run in
background Blender processes, several at once), and the comparison report.
"""
import argparse
import configparser
import html
import json
import lzma
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatch
from pathlib import Path

try:
    import bpy
    import bmesh
    from mathutils import Matrix, Vector, geometry
    from mathutils.bvhtree import BVHTree
except ImportError:  # only the bake and the image comparison need Blender
    bpy = None

TOOL_FILE = Path(__file__).resolve()
TOOL = TOOL_FILE.parent
SOURCEIO_TESTED = '5.5.4'


# ==================================================================================================
# Settings
# ==================================================================================================

class Opt:
    def __init__(self, section, key, default, help, choices=None):
        self.section, self.key, self.default, self.help, self.choices = section, key, default, help, choices

    def parse(self, text):
        text = text.strip()
        if isinstance(self.default, bool):
            if text.lower() in ('yes', 'true', 'on', '1'):
                return True
            if text.lower() in ('no', 'false', 'off', '0'):
                return False
            raise ValueError('%s must be yes or no, not "%s"' % (self.key, text))
        if isinstance(self.default, int):
            return int(text)
        if isinstance(self.default, float):
            return float(text)
        if self.choices and text not in self.choices:
            raise ValueError('%s must be one of %s, not "%s"' % (self.key, ', '.join(self.choices), text))
        return text

    def show(self, value):
        return ('yes' if value else 'no') if isinstance(value, bool) else str(value)


# Every option once: sck_bake.ini, the command line and the help are all built from this list.
OPTIONS = [
    # Paths: empty means found automatically.
    Opt('paths', 'repo', '', 'The gamemode whose weapons you bake: its folder, the one with gamemode and entities '
        'in it. Empty: the game\'s gamemodes\\sandbox (set it to your Zombie Survival).'),
    Opt('paths', 'gmod', '', "Garry's Mod's install folder (with gmod.exe). Empty: found through Steam."),
    Opt('paths', 'game_dir', '', 'The garrysmod folder the game runs from to read the weapons and for the in-game '
        'test. Empty: <gmod>\\garrysmod.'),
    Opt('paths', 'blender', '', 'blender.exe. Empty: found automatically (sck_bake.bat reads this line too).'),
    Opt('paths', 'studiomdl', '', "studiomdl.exe. Empty: the one that comes with Garry's Mod."),
    Opt('paths', 'work', 'work', 'Where everything the tool makes goes (relative to this folder).'),
    Opt('paths', 'content', '', 'More content to read before everything else: folders, *_dir.vpk or .gma files, '
        'separated by ; . Only needed when the game uses content the tool can\'t find (see "check").'),

    Opt('bake', 'simplify_view', 0.0, 'Simplify viewmodel parts: how far the surface may move, in game units '
        '(0.005 stays under half a pixel at 4K). Only parts lit per pixel are simplified (on per-vertex lit ones the '
        'shading follows the vertices). Off by default: 0.02 saves about 16%, but on detailed guns the highlights '
        'and texture move visibly (a detailed rifle: 0.26% of the screen, measured).'),
    Opt('bake', 'simplify_world', 0.0, 'The same for world models (other players\' guns). 0 = off.'),
    Opt('bake', 'merge_flat', True, 'Merge triangles that lie flat together into bigger ones, only where the texture '
        'and shading draw exactly the same afterwards. Saves little (about 1%), changes nothing seen.'),
    Opt('bake', 'remove_hidden', True, 'Drop faces nothing can ever see (ends of parts sunk into other parts) and '
        'faces exactly covered by a part SCK draws later.'),
    Opt('bake', 'skins', True, 'Weapons with the same shape share one model and each colour scheme is a skin. '
        'no = one model per look.'),
    Opt('bake', 'share_parts', True, 'A part that is the same in the viewmodel and the world model is stored once.'),
    Opt('bake', 'own_bones', True, 'A part that is the same size in view and world but placed differently is stored '
        'once, on its own bone. (Parts sized differently get one copy each: a bone that scales would darken the '
        'lighting, measured.)'),
    Opt('bake', 'light_groups', 1, 'Most draws a model is lit from, per bone. SCK lights each part at its own point '
        'and one draw is lit from one; with more, parts lit far from the rest get a draw of their own. Off (1) by '
        'default: measured no difference on the guns it was made for (light points ~10 units apart), and a gun with '
        'see-through layers can need many more draws.'),
    Opt('bake', 'light_radius', 6.0, 'How far, in game units, a part may be lit from away from its draw\'s light '
        'point before it gets a draw of its own (up to light_groups).'),
    Opt('bake', 'only_accessible', True, '"all" and wildcards bake only weapons players can get (shops, drops, '
        'crafting, enabled branches and zombie classes, season content); no = every weapon in the game. Weapons '
        'named one by one are always baked.'),
    Opt('bake', 'skip_lua', 'translations, vgui', 'For "only accessible": Lua files and folders (names, wildcards '
        'allowed, separated by commas) whose weapon names don\'t count as gameplay code handing weapons out.'),
    Opt('bake', 'skip_lua_containing', '', 'For "only accessible": Lua files in a folder that contain a text are '
        'skipped too, as folder: text (e.g. a marker the gamemode puts in disabled content).'),
    Opt('bake', 'skip_calls', '', 'For "only accessible": lines calling these functions (separated by commas) '
        'don\'t count either (e.g. one that registers an upgrade branch as its own weapon).'),
    Opt('bake', 'entities', True, '"all" and wildcards also bake entities with SCK of their own that gameplay code '
        'creates (flesh crafts, thrown grenades, projectiles, props): each draws many props, wherever it shows up. '
        'no = weapons only.'),
    Opt('bake', 'view', True, 'Bake viewmodels.'),
    Opt('bake', 'world', True, 'Bake world models.'),
    Opt('bake', 'map_materials', 'texture', 'A part with a map (brush) material, which SCK shows with a colour that '
        'changes from map to map: "texture" bakes its real texture, the same on every map; "keep" leaves the part '
        'to SCK, so it looks exactly as now.', ('texture', 'keep')),
    Opt('bake', 'folder', 'sck_bake', 'Models go to models/<folder>/, generated materials to '
        'materials/models/<folder>/.'),
    Opt('bake', 'max_materials', 64, 'Split limit: materials per model, every skin\'s counted (Source: 64).'),
    Opt('bake', 'max_vertices', 60000, 'Split limit: vertices per model (Source: 65536, some headroom kept).'),
    Opt('bake', 'max_bones', 120, 'Split limit: bones per model (Source: 128).'),
    Opt('bake', 'max_bodygroups', 32, 'Split limit: draw groups (bodygroups) per model (Source: 32; more crashes the game).'),
    Opt('bake', 'jobs', 0, 'Blender processes baking at once. 0 = automatic (a quarter of the CPU threads, '
        'at most 8).'),

    Opt('steps', 'test', True, 'After baking, compare SCK and baked in game (screenshots in the report).'),
    Opt('steps', 'test_each', 'look', '"look" tests every colour scheme; "model" only one per model (much '
        'faster for big batches).', ('look', 'model')),
    Opt('steps', 'perf', False, 'After baking, also run the render-time test (bots holding the gun).'),
    Opt('steps', 'add', False, 'Add to the last result instead of starting a new one (weapons baked again '
        'are replaced). Lets you bake the whole arsenal in parts.'),

    Opt('test', 'map', 'gm_construct', 'Map for the in-game test (any map the gamemode runs on).'),
    Opt('test', 'season', '', 'A season the test game and entity recordings act out (summer, halloween, christmas, '
        'valentines, easter), for content that only exists then. Empty: the date\'s.'),
    Opt('test', 'bots', 20, 'Bots in the render-time test.'),
    Opt('test', 'perf_weapon', '', 'Weapon class the bots hold. Empty: the first weapon baked.'),
    Opt('test', 'spot', '', 'Where the player stands for the screenshots: x y z (type getpos in the game\'s console). '
        'Empty: the brightest open spot the game finds on the map.'),
    Opt('test', 'max_difference', 0.1, 'A look whose worst screenshot has more than this % of pixels clearly '
        'different from SCK is rejected: the game keeps drawing it with SCK, and the report shows why.'),
    Opt('test', 'auto_keep', 2, 'A rejected look gets this many more tries: the test finds which parts the '
        'differing pixels belong to, those parts stay in SCK, and the rest is baked and tested again. What it '
        'learns is kept in work/auto_keep.json for later bakes. 0 = off (the whole look stays SCK).'),
    Opt('test', 'hidden_window', True, 'Run the game on a hidden desktop, so it can\'t take your mouse and '
        'keyboard while it runs.'),
    Opt('test', 'port', 32901, 'The test game\'s server port (it also uses the next two), so it can run '
        'beside your own game.'),
    Opt('test', 'launch_options', '', 'More launch options for the test game.'),
]
BY_KEY = {o.key: o for o in OPTIONS}
SECTIONS = ('paths', 'bake', 'steps', 'test')
RULE_KEYS = {'keep': 'list', 'bake': 'list', 'skip': 'bool', 'simplify_view': 'float', 'simplify_world': 'float',
             'view': 'bool', 'world': 'bool', 'test_keys': 'text', 'light_groups': 'float', 'light_radius': 'float'}


def read_settings():
    """sck_bake.ini (shared, in git), then sck_bake.local.ini (this PC only) on top. Sections
    other than the four option sections are per-weapon exceptions."""
    values = {o.key: o.default for o in OPTIONS}
    rules = {}
    for path in (TOOL / 'sck_bake.ini', TOOL / 'sck_bake.local.ini'):
        if not path.exists():
            continue
        cp = configparser.ConfigParser(interpolation=None, comment_prefixes=(';', '#'), strict=False)
        cp.optionxform = str.lower
        cp.read(path, encoding='utf-8-sig')
        for section in cp.sections():
            name = section.strip().lower()
            for key, text in cp.items(section):
                if name in SECTIONS:
                    opt = BY_KEY.get(key)
                    if opt is None or opt.section != name:
                        raise SystemExit('%s: unknown setting "%s" in [%s]' % (path.name, key, section))
                    values[key] = opt.parse(text)
                else:
                    add_rule(rules, name, key, text, path.name)
    return values, rules


def add_rule(rules, cls, key, text, where):
    rule = rules.setdefault(cls.lower(), {})
    if key.startswith('skin_') and len(key) > 5:
        # skin_<name> = old material > new material, ...: one more colour scheme (skin) in the model.
        swaps = []
        for pair in text.split(','):
            if pair.strip():
                old, sep, new = pair.partition('>')
                if not sep or not old.strip() or not new.strip():
                    raise SystemExit('%s: %s for %s must be "old material > new material"' % (where, key, cls))
                swaps.append([old.strip(), new.strip()])
        rule['skins'] = dict(rule.get('skins') or {}, **{key[5:]: swaps})
        return
    kind = RULE_KEYS.get(key)
    if kind is None:
        raise SystemExit('%s: unknown setting "%s" for %s (use %s, or skin_<name>)' % (where, key, cls, ', '.join(RULE_KEYS)))
    if kind == 'list':
        rule[key] = rule.get(key, []) + [p.strip() for p in text.split(',') if p.strip()]
    elif kind == 'bool':
        rule[key] = Opt('', key, True, '').parse(text)
    elif kind == 'text':
        rule[key] = text.strip()
    else:
        rule[key] = float(text)


# ==================================================================================================
# Paths and content
# ==================================================================================================

def steam_libraries():
    out = []
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Valve\Steam') as key:
            steam = Path(winreg.QueryValueEx(key, 'SteamPath')[0])
        out.append(steam)
        vdf = steam / 'steamapps' / 'libraryfolders.vdf'
        if vdf.exists():
            for m in re.finditer(r'"path"\s+"([^"]+)"', vdf.read_text(encoding='utf-8', errors='replace')):
                out.append(Path(m.group(1).replace('\\\\', '\\')))
    except OSError:
        pass
    return out


class Paths:
    """Every path the tool uses, from the settings or found automatically."""

    def __init__(self, s):
        self.problems = []
        self.gmod = Path(s['gmod']) if s['gmod'] else None
        if self.gmod is None:
            for lib in steam_libraries():
                if (lib / 'steamapps' / 'common' / 'GarrysMod').is_dir():
                    self.gmod = lib / 'steamapps' / 'common' / 'GarrysMod'
                    break
        if not self.gmod or not self.gmod.is_dir():
            self.problems.append("gmod: Garry's Mod not found (set gmod in sck_bake.local.ini)")
            self.gmod = Path('GarrysMod-not-found')
        self.game_dir = Path(s['game_dir']) if s['game_dir'] else self.gmod / 'garrysmod'
        is_repo = lambda p: (p / 'gamemode').is_dir() and (p / 'entities').is_dir()
        if s['repo']:
            self.repo = Path(s['repo'])
        else:
            # Sandbox: every Garry's Mod has it. Set repo to your Zombie Survival's folder.
            self.repo = self.game_dir / 'gamemodes' / 'sandbox'
        if not is_repo(self.repo):
            self.problems.append('repo: no gamemode at %s (set repo in sck_bake.local.ini to the folder of the gamemode '
                                 'whose weapons you bake, the one with gamemode and entities in it)' % self.repo)
        self.exe = next((p for p in (self.gmod / 'bin' / 'win64' / 'gmod.exe', self.gmod / 'gmod.exe',
                                     self.gmod / 'hl2.exe') if p.exists()), None)
        self.studiomdl = Path(s['studiomdl']) if s['studiomdl'] else next(
            (p for p in (self.gmod / 'bin' / 'win64' / 'studiomdl.exe', self.gmod / 'bin' / 'studiomdl.exe') if p.exists()), None)
        if not self.studiomdl or not self.studiomdl.exists():
            self.problems.append("studiomdl: not found (it comes with Garry's Mod; set studiomdl)")
        # sck_bake.bat passes the Blender it found; the tool itself runs on the Python inside it.
        self.blender = Path(s['blender'] or os.environ.get('SCK_BAKE_BLENDER') or (bpy.app.binary_path if bpy else '') or
                            Path(sys.executable).resolve().parents[3] / 'blender.exe')
        if not self.blender.is_file():
            self.problems.append('blender: %s not found (set blender in sck_bake.local.ini)' % self.blender)
        work = Path(s['work'])
        self.work = work if work.is_absolute() else TOOL / work
        self.dump = self.work / 'dump'
        self.out = self.work / 'out'
        self.compiled = self.work / 'compile'
        self.result = self.work / 'result'
        self.shots = self.work / 'shots'
        self.logs = self.work / 'logs'
        self.extra = [Path(p.strip()) for p in s['content'].split(';') if p.strip()]
        # What the "only accessible" code scan skips (referenced_weapons).
        split = lambda v: [x.strip() for x in str(v or '').split(',') if x.strip()]
        folder, _, marker = str(s['skip_lua_containing'] or '').partition(':')
        self.scan = {'skip': split(s['skip_lua']), 'folder': folder.strip(), 'containing': marker.strip(),
                     'calls': split(s['skip_calls'])}

    def gamemode_name(self):
        """The folder name the game knows this gamemode by."""
        gamemodes = self.game_dir / 'gamemodes'
        if gamemodes.is_dir():
            for folder in gamemodes.iterdir():
                try:
                    if folder.is_dir() and folder.resolve() == self.repo.resolve():
                        return folder.name, None
                except OSError:
                    pass
            if (gamemodes / self.repo.name).is_dir():
                return self.repo.name, ('the game\'s gamemodes\\%s is not %s, so the game shows that copy\'s '
                                        'weapons' % (self.repo.name, self.repo))
        return None, 'the game doesn\'t have the gamemode %s in %s (link or copy it there)' % (self.repo.name, gamemodes)


def workshop_ids(P):
    """The Workshop packs the server sends players, in its order: resource.AddWorkshop in the
    gamemode's init.lua, then in the server addons the game runs (an addon can send its own packs,
    e.g. textures the gamemode's weapons use). Commented-out lines don't count."""
    texts = []
    init = P.repo / 'gamemode' / 'init.lua'
    if init.exists():
        texts.append(init.read_text(encoding='utf-8', errors='replace'))
    addons = P.game_dir / 'addons'
    for addon in sorted(addons.iterdir()) if addons.is_dir() else []:
        if addon.name == 'sck_bake_tool' or not (addon / 'lua').is_dir():
            continue
        for root, _, files in os.walk(addon / 'lua', followlinks=True):
            for f in sorted(files):
                if f.endswith('.lua'):
                    texts.append((Path(root) / f).read_text(encoding='utf-8', errors='replace'))
    ids = []
    for text in texts:
        text = re.sub(r'--\[(=*)\[.*?\]\1\]', '', text, flags=re.S)
        for wid in re.findall(r'(?m)^\s*resource\.AddWorkshop\(\s*"(\d+)"', text):
            if wid not in ids:
                ids.append(wid)
    return ids


def workshop_gma(P, wid):
    """Where this PC has a Workshop pack: the game's download cache or Steam's Workshop folder."""
    steamapps = P.gmod.parent.parent
    found = [P.game_dir / 'cache' / 'workshop' / (wid + '.gma'), P.gmod / 'garrysmod' / 'cache' / 'workshop' / (wid + '.gma')]
    found += sorted((steamapps / 'workshop' / 'content' / '4000' / wid).glob('*.gma'))
    return next((f for f in found if f.exists()), None)


def mount_cfg(game_dir):
    cfg = game_dir / 'cfg' / 'mount.cfg'
    if not cfg.exists():
        return []
    text = '\n'.join(l for l in cfg.read_text(encoding='utf-8', errors='replace').splitlines() if not l.strip().startswith('//'))
    return [Path(m.group(2)) for m in re.finditer(r'"([^"]+)"\s+"([^"]+)"', text)]


def content_sources(P):
    """Where the game finds models and materials, in its order: what the bake reads. Returns
    [(kind, path)] and the problems found."""
    out, notes = [], []

    def add(kind, path):
        if (kind, str(path)) not in [(k, str(p)) for k, p in out]:
            out.append((kind, path))

    def add_any(path):
        if path.suffix.lower() == '.gma':
            add('gma', path)
        elif path.name.lower().endswith('_dir.vpk'):
            add('vpk', path)
        elif path.is_dir():
            for vpk in sorted(path.glob('*_dir.vpk')):
                add('vpk', vpk)
            add('dir', path)
        else:
            notes.append('content: %s not found' % path)

    if (P.repo / 'content').is_dir():
        add('dir', P.repo / 'content')
    for path in P.extra:
        add_any(path)
    for wid in workshop_ids(P):
        gma = workshop_gma(P, wid)
        if gma:
            add('gma', gma)
        else:
            notes.append('Workshop pack %s not found: subscribe to it (or join the server once), or add it to content=' % wid)
    # Garry's Mod's own files come before the base game content (its gameinfo.txt order): it ships
    # its own versions of some models (e.g. w_pist_glock18.mdl with a different skeleton).
    if (P.gmod / 'garrysmod' / 'garrysmod_dir.vpk').exists():
        add('vpk', P.gmod / 'garrysmod' / 'garrysmod_dir.vpk')
    engine = P.gmod / 'sourceengine'
    preferred = ['hl2_textures_dir.vpk', 'hl2_misc_dir.vpk', 'content_hl2_dir.vpk', 'content_cstrike_dir.vpk']
    for name in preferred + sorted(p.name for p in engine.glob('*_dir.vpk') if 'sound' not in p.name and p.name not in preferred):
        if (engine / name).exists():
            add('vpk', engine / name)
    for game in mount_cfg(P.game_dir):
        if game.is_dir():
            add_any(game)
    # Garry's Mod's fallback content (HL1 and CS:S models and materials every player has), used
    # only where nothing above has the file.
    if (P.gmod / 'garrysmod' / 'fallbacks_dir.vpk').exists():
        add('vpk', P.gmod / 'garrysmod' / 'fallbacks_dir.vpk')
    return out, notes


def gma_index(path):
    """A Workshop .gma's files: name -> (offset, size). Only the header is read."""
    size = 1 << 22
    with open(path, 'rb') as f:
        while True:
            f.seek(0)
            data = f.read(size)
            try:
                return _gma_entries(data)
            except (ValueError, struct.error):
                if len(data) < size:
                    raise ValueError('not a readable .gma: %s' % path)
                size *= 4


def _gma_entries(data):
    if data[:4] != b'GMAD':
        raise ValueError('not a gma')
    version = data[4]
    pos = 4 + 1 + 8 + 8

    def cstring():
        nonlocal pos
        end = data.index(b'\0', pos)
        text = data[pos:end].decode('utf-8', 'replace')
        pos = end + 1
        return text

    if version > 1:
        while cstring():  # required content
            pass
    cstring(), cstring(), cstring()  # name, description, author
    pos += 4
    entries = []
    while True:
        number = struct.unpack_from('<I', data, pos)[0]
        pos += 4
        if number == 0:
            break
        name = cstring()
        size = struct.unpack_from('<q', data, pos)[0]
        pos += 12  # size, crc
        entries.append((name.lower().replace('\\', '/'), size))
    index, offset = {}, pos
    for name, size in entries:
        index[name] = (offset, size)
        offset += size
    return index


# ==================================================================================================
# Choosing weapons
# ==================================================================================================

def family(cls):
    """A class and the classes it's built from: weapon_zs_rifle_r1_q2 -> _r1_q2, _r1, rifle (upgrade
    branches and quality tiers)."""
    out = [cls]
    while re.search(r'_[q-z]\d+$', out[-1]):
        out.append(re.sub(r'_[q-z]\d+$', '', out[-1]))
    return out


_alt_cache = {}


def code_class(P, cls):
    """The class whose file holds a class's code. An upgrade branch that is another weapon
    runs that weapon's code, not its
    base's; the game read says which branch a class is and which weapon a branch is."""
    key = str(P.dump)
    if key not in _alt_cache:
        path, alts = P.dump / 'access.json', {}
        if path.exists():
            facts = json.loads(path.read_text(encoding='utf-8'))
            branch_alt = {(base, b.get('no')): b.get('alt') for base, info in (facts.get('branches') or {}).items()
                          for b in info.get('branches') or [] if b.get('alt')}
            for name, v in (facts.get('variants') or {}).items():
                alt = branch_alt.get((v.get('base'), v.get('branch')))
                if alt:
                    alts[name] = alt
        _alt_cache[key] = alts
    return _alt_cache[key].get(cls, cls)


def source_files(repo, cls):
    root = repo / 'entities' / 'weapons'
    for name in family(cls):
        files = [root / (name + '.lua')] + [root / name / n for n in ('shared.lua', 'cl_init.lua')]
        files = [f for f in files if f.exists()]
        if files:
            return [str(f.relative_to(repo)).replace('\\', '/') for f in files]
    # An entity with SCK of its own (a flesh craft): its files and its base's (ENT.Base), where
    # shared code like the flesh crafts' jiggle lives.
    root, out, name = repo / 'entities' / 'entities', [], cls.split('.')[0]
    while name and len(out) < 24:
        # A folder entity: every file in it (drawing code can sit in cl_animations.lua and the like).
        files = [root / (name + '.lua')] + (sorted((root / name).glob('*.lua')) if (root / name).is_dir() else [])
        files = [f for f in files if f.exists()]
        if not files:
            break
        out += [str(f.relative_to(repo)).replace('\\', '/') for f in files]
        base = re.search(r'ENT\.Base\s*=\s*["\']([\w]+)["\']', ''.join(f.read_text(encoding='utf-8', errors='replace') for f in files))
        name = base.group(1) if base and base.group(1) != name else None
    return out


def recorded_prop_looks(P):
    """Entities that build their look from props in code (capture points, per type), from their
    recordings (sck_bake.bat entities): the props that stay put, as an SCK table on the entity's root
    bone, so they bake like any other look. Props that move, that the code draws by hand or hides, or
    that it scales with a turned matrix stay with the code."""
    out = []
    for path in sorted((P.work / 'entities').glob('*.json')) if (P.work / 'entities').is_dir() else []:
        capture = json.loads(path.read_text(encoding='utf-8'))
        if not capture.get('rootBone') or not capture.get('frames'):
            continue
        still, _, by_code = entity_motion(capture)
        elements = {}
        for name in still:
            st = capture['frames'][-1]['props'].get(name)
            if not st or name in by_code or st.get('noDraw') or st.get('submaterials') or st.get('renderMode', 0) != 0:
                continue
            if (st.get('angleError') or 0) > 0.01:
                continue  # turned in a way an SCK angle can't say (none of its sign conventions fit)
            size = [1.0, 1.0, 1.0]
            m = st.get('matrix')
            if m:
                if any(abs(m[r][c]) > 1e-4 for r in range(3) for c in range(3) if r != c) or any(abs(m[r][3]) > 1e-4 for r in range(3)):
                    continue
                size = [m[0][0], m[1][1], m[2][2]]
            scale = st.get('scale') or 1
            elements[name] = {'type': 'Model', 'model': st['model'], 'bone': capture['rootBone'], 'rel': '',
                              'pos': st['pos'], 'angle': st['ang'], 'size': [s * scale for s in size],
                              'color': st.get('color') or [255, 255, 255, 255], 'material': st.get('material') or '',
                              'skin': st.get('skin') or 0, 'bodygroup': st.get('bodygroups') or {},
                              'surpresslightning': False, 'pose': st.get('bones')}
        if len(elements) > 1:
            out.append({'classes': [capture['id']], 'recipe': {'VElements': {}, 'WElements': elements, 'Entity': True,
                                                               'Props': True, 'WorldModel': capture.get('model'),
                                                               'ShowWorldModel': True}})
    return out


def read_dump_looks(P):
    path = P.dump / 'looks.json'
    if not path.exists():
        return None
    looks = json.loads(path.read_text(encoding='utf-8')) + recorded_prop_looks(P)
    # An empty part ({} in the SCK table, [] once the game writes it out) draws nothing: SCK skips it
    # and code that uses one removes it first (the Fetid Maw's body).
    for look in looks:
        for table in ('VElements', 'WElements'):
            elements = look['recipe'].get(table)
            if isinstance(elements, dict):
                look['recipe'][table] = {k: v for k, v in elements.items() if isinstance(v, dict) and v}
        recipe = look['recipe']
        if recipe.get('Entity') and not (recipe.get('WorldModel') or recipe.get('ViewModel')):
            recipe['BoneModel'] = entity_model(P.repo, look['classes'][0])
    return looks


def entity_model(repo, cls):
    """The model an entity sets on itself in code (self:SetModel("...") in its own files), when it
    sets only one: its parts hang on that model's bones, and SCK draws nothing for a part whose bone
    the model lacks (a part on a hand bone of a crate model that has none)."""
    found = set()
    for f in source_files(repo, cls):
        text = (repo / f).read_text(encoding='utf-8', errors='replace')
        found |= {m.lower() for m in re.findall(r'self:SetModel\(\s*["\']([^"\']+\.mdl)["\']', text)}
    return found.pop() if len(found) == 1 else None


def expand_wanted(wanted):
    out = []
    for w in wanted:
        if w.startswith('@'):
            path = Path(w[1:])
            if not path.is_absolute():
                path = Path.cwd() / path
            out += [l.split(';')[0].strip() for l in path.read_text(encoding='utf-8').splitlines() if l.strip() and not l.strip().startswith(';')]
        else:
            out += [x for x in re.split(r'[\s,]+', w) if x]
    return [w.lower() for w in out]


def accessible_classes(P, known):
    """The weapon classes players can get, from the game read (shop items that aren't hidden, enabled
    zombie classes, and what the gamemode's own rules add: server-only lists and other ways players
    get weapons, from sck_bake.local.lua) plus every weapon gameplay code hands out
    (referenced_weapons), each with its quality tiers and enabled upgrade branches.
    None if the game read has no access facts (an older read)."""
    path = P.dump / 'access.json'
    if not path.exists():
        return None
    facts = json.loads(path.read_text(encoding='utf-8'))
    if facts.get('shop') is False:
        # A gamemode without a shop list (not Zombie Survival): nothing tells what players can get.
        return None
    server = P.dump / 'access_server.json'
    seeds = set(json.loads(server.read_text(encoding='utf-8'))) if server.exists() else set()
    # Shop items that aren't hidden, and weapons players get some other way.
    seeds |= {i['swep'] for i in facts.get('items') or [] if not i.get('hidden')}
    seeds |= set(facts.get('extra') or [])
    seeds |= referenced_weapons(P)
    branches, variants = facts.get('branches') or {}, facts.get('variants') or {}
    out, seen = set(), set()

    def class_of(root, quality, branch):
        return root if quality == 0 and not branch else '%s_%s%d' % (root, chr(113 + (branch or 0)), quality)

    def add(cls):
        # A weapon without SCK still leads to its tiers and branches, which may have some.
        if cls in seen or (cls not in known and cls not in branches and cls not in variants):
            return
        seen.add(cls)
        if cls in known:
            out.add(cls)
        variant = variants.get(cls) or {}
        root, branch = variant.get('base') or cls, variant.get('branch')
        info = branches.get(root) or {}
        if not info.get('cannotUpgrade'):
            for q in (1, 2, 3):
                add(class_of(root, q, branch))
        if branch is None:
            add(root)
            for b in info.get('branches') or []:
                if b.get('disabled'):
                    continue
                if b.get('alt'):
                    add(b['alt'])
                for q in (0, 1, 2, 3):
                    add(class_of(root, q, int(b['no'])))
    for cls in seeds:
        add(cls)
    for z in facts.get('zombies') or []:
        if not z.get('disabled') or z.get('season'):
            add(z['swep'])
    return out


def referenced_weapons(P):
    """Weapon classes gameplay code names: fishing loot, drops, crafting in any mode, season content,
    bonus crates, map scripts, deployables handing out their tools... Not counted: commented-out
    code, names that only list weapons (kill icons, translations, menus, the weapon database), the
    shop list (its flags are in the game read), base classes, upgrade branches (the game read has
    them, disabled ones marked), a weapon file naming itself or its tier copies, and what the
    skip_lua, skip_lua_containing and skip_calls settings leave out."""
    scan = P.scan
    skipped = lambda name: any(fnmatch(name.lower(), pattern.lower()) for pattern in scan['skip'])
    base_line = re.compile(r'(?m)^.*(SWEP\.Base\s*=|DEFINE_BASECLASS|BaseClass\s*=).*$')
    found, named_after_own, bases = set(), set(), set()
    for root in (P.repo / 'gamemode', P.repo / 'entities'):
        for f in root.rglob('*.lua'):
            if skipped(f.name) or any(skipped(p.name) for p in f.relative_to(root).parents if p.name):
                continue
            text = f.read_text(encoding='utf-8', errors='replace')
            if scan['containing'] and f.parent.name == scan['folder'] and scan['containing'] in text:
                continue
            text = re.sub(r'--\[(=*)\[.*?\]\1\]|--[^\n]*', '', text, flags=re.S)
            for line in base_line.finditer(text):
                bases |= {n.lower() for n in re.findall(r'["\'](weapon_[a-z0-9_]+)["\']', line.group(0), re.I)}
            text = base_line.sub('', text)
            for call in scan['calls']:
                text = re.sub(r'(?m)^.*\b%s\(.*$' % re.escape(call), '', text)
            text = re.sub(r'killicon\.Add\([^\n]*|killicon\s*=\s*["\'][^"\'\n]*["\']', '', text, flags=re.I)
            own = f.stem if f.parent.name == 'weapons' else f.parent.name if f.parent.parent.name == 'weapons' else None
            for name in re.findall(r'["\'](weapon_[a-z0-9_]+)["\']', text, re.I):
                name = name.lower()
                # A weapon that hands out another one named after it counts (e.g. a combined mode);
                # its own name, tier copies (_q1, _r0...) and bases named after it don't.
                if own and (name == own or re.fullmatch(re.escape(own) + r'_[q-z]\d', name)):
                    continue
                (named_after_own if own and name.startswith(own + '_') else found).add(name)
    return found | (named_after_own - bases)


def referenced_entities(P, classes):
    """The entities gameplay code creates: their class name in quotes in Lua outside their own files
    (ents.Create("..."), a weapon's ThrownProjectile, a craft's build list...)."""
    if not classes:
        return set()
    # A recorded look (<class>.<type>) counts through its entity class.
    bases = {c.split('.')[0] for c in classes}
    own = {c: {str(P.repo / f) for f in source_files(P.repo, c)} for c in bases}
    pattern = re.compile(r'["\'](%s)["\']' % '|'.join(re.escape(c) for c in sorted(bases, key=len, reverse=True)))
    found = set()
    for folder in ('gamemode', 'entities'):
        for path in (P.repo / folder).rglob('*.lua'):
            text = path.read_text(encoding='utf-8', errors='replace')
            for m in pattern.finditer(re.sub(r'--\[\[.*?\]\]|--[^\n]*', '', text, flags=re.S)):
                if str(path) not in own[m.group(1)]:
                    found.add(m.group(1))
    return {c for c in classes if c.split('.')[0] in found}


def select_looks(P, looks, wanted, rules, only_accessible=True, entities=True):
    """The looks (distinct SCK setups) the chosen weapons cover, as bake recipes. entities: "all" and
    wildcards also take entities with SCK of their own that gameplay code creates."""
    wanted = expand_wanted(wanted)
    everything = 'all' in wanted
    patterns = [w for w in wanted if any(c in w for c in '*?[')]
    names = set(wanted) - set(patterns) - {'all'}
    chosen, seen = {}, set()
    # "all" and wildcards: only weapons players can get (named weapons are always baked).
    reachable = None
    if (everything or patterns) and only_accessible:
        reachable = accessible_classes(P, {c for look in looks for c in look['classes']})
        if reachable is None:
            say('Note: no list of the weapons players can get (the gamemode has no shop list, or an older game '
                'read: --refresh); baking every one.')
    used = referenced_entities(P, {c for l in looks if l['recipe'].get('Entity') for c in l['classes']}) \
        if (everything or patterns) and entities else set()
    for look in looks:
        classes = sorted(look['classes'], key=lambda c: (len(c), c))
        fams = {c: family(c) for c in classes}
        named = any(f in names for c in classes for f in fams[c]) or any(c.split('.')[0] in names for c in classes)
        if look['recipe'].get('Entity'):
            in_use = any(c in used for c in classes)
            hit = named or in_use and (everything or any(fnmatch(c, p) for c in classes for p in patterns))
        else:
            if reachable is not None and not any(c in reachable for c in classes) and not named:
                continue
            hit = everything and any(source_files(P.repo, code_class(P, c)) for c in classes[:1])
            hit = hit or named or any(fnmatch(c, p) for c in classes for p in patterns)
        if not hit:
            continue
        rule = {}
        for c in classes:
            for f in reversed(fams[c]):  # base class first, the class itself wins
                for key, value in rules.get(f, {}).items():
                    if isinstance(value, list):
                        rule[key] = rule.get(key, []) + value
                    elif isinstance(value, dict):
                        rule[key] = dict(rule.get(key) or {}, **value)
                    else:
                        rule[key] = value
        if rule.get('skip'):
            continue
        seen.update(classes)
        ident = re.sub(r'[^a-z0-9_]+', '_', classes[0].lower().removeprefix('weapon_zs_'))
        recipe = dict(look['recipe'])
        recipe.update(id=ident, sourceWeapon=classes[0], classes=classes, sourceFiles=source_files(P.repo, code_class(P, classes[0])),
                      overrides={k: sorted(set(v)) if isinstance(v, list) else v for k, v in rule.items()})
        if recipe.get('VElementsL') and recipe.get('VElementsR'):
            # Akimbo: each hand is its own viewmodel, drawn with its own table (SCK: VElementsR on the
            # right, VElementsL on the left). The right hand and the world model are this look; the
            # left hand is a look of its own, so each hand is one baked draw, like each SCK draw.
            left = dict(recipe, id=ident + '_left', VElements=recipe['VElementsL'], WElements={}, hand='left',
                        viewTable='VElementsL', viewOrder='vl', ViewModelFlip=recipe.get('ViewModelFlipLeft', False))
            recipe.update(VElements=recipe['VElementsR'], hand='right', viewTable='VElementsR', viewOrder='vr')
            chosen[ident + '_left'] = left
        chosen[ident] = recipe
    # Parts earlier tests found looking different from SCK (see learn_keeps).
    learned = read_auto_keep(P)
    for ident, recipe in chosen.items():
        recipe['autoKeep'] = learned.get(ident) or {}
    missing = [n for n in names if not any(n in family(c) for c in seen)]
    return chosen, missing


def tool_stamp():
    """Changes whenever the tool's code does."""
    import hashlib
    digest = hashlib.sha1()
    for name in ('sck_bake.py', 'sck_bake.lua'):
        digest.update((TOOL / name).read_bytes())
    return digest.hexdigest()[:12]


def read_auto_keep(P):
    """What earlier tests learned (learn_keeps), if this same tool learned it: a part kept because an
    older tool baked it wrong may bake right now, so after a tool update everything is learned anew."""
    path = P.work / 'auto_keep.json'
    learned = json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
    if learned.get('_tool') != tool_stamp():
        return {'_tool': tool_stamp()}
    return learned


def learn_keeps(P, s):
    """After a test: for each rejected look, the baked parts most of its differing pixels belong to
    (sck_bake.lua capture_ids, owners_of) are kept in SCK from now on (work/auto_keep.json). Only
    parts that matter: together most of those pixels, each at least a twentieth of them. Returns
    the ids of the looks that changed."""
    test_path, manifest_path = P.work / 'test.json', P.result / 'sck_bake_manifest.json'
    if not test_path.exists() or not manifest_path.exists():
        return set()
    test = json.loads(test_path.read_text(encoding='utf-8'))
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    looks = {l['id']: l for g in manifest['groups'].values() for l in g['looks']}
    by_tag = {re.sub(r'[^a-z0-9_]+', '_', i.lower()): l for i, l in looks.items()}
    learned = read_auto_keep(P)
    changed = set()
    # Looks baked into one model (tiers and copies of a weapon) keep the same parts, so they still
    # share one model after the rebake instead of each getting a model of its own.
    mates = {l['id']: [m['id'] for m in g['looks'] if not m.get('swaps')] for g in manifest['groups'].values() for l in g['looks']}

    def keep(target_id, key, name):
        mode = 'world' if key == 'w' else 'view'
        for mate in mates.get(target_id) or [target_id]:
            if name in ((looks.get(mate) or {}).get(mode) or {}).get('keep', []):
                continue  # SCK draws it already: something else differs
            entry = learned.setdefault(mate, {})
            if name not in entry.get(key, []):
                entry[key] = sorted(entry.get(key, []) + [name])
                changed.add(mate)

    for test_entry in test.get('tests', []):
        look = by_tag.get(test_entry['tag'])
        if not look or look.get('swaps'):
            continue
        # Parts weapon code changed while the test played (reject_failed): SCK draws them.
        for key, names in (manifest.get('codeChanged') or {}).get(look['id'], {}).items():
            mode = 'world' if key == 'w' else 'view'
            for name in names:
                # An akimbo weapon's left hand is a look of its own: the part goes where it was baked.
                targets = [i for i in (look['id'], look['id'] + '_left')
                           if name in ((looks.get(i) or {}).get(mode) or {}).get('parts', {})]
                for target_id in targets or [look['id']]:
                    keep(target_id, key, name)
        if look['id'] not in manifest.get('rejected', {}):
            continue
        # Shares are of the differing pixels some SCK part owns: pixels no SCK part draws (where the
        # bake draws something SCK doesn't, or effects) can't be blamed on a part, and counting them
        # would hide the part that is wrong. A part needs at least a few hundred pixels. Parts that
        # don't count (map materials, SCK's lighting glitch: excused_parts) are never kept.
        counts, total, least = {}, 0, 0
        for key, d in test.get('diffs', {}).items():
            tag, _ = key.rsplit('.', 1)
            if tag != test_entry['tag'] or counted_difference(d, look, looks) <= s['max_difference']:
                continue
            exempt = excused_parts(d, look, looks)
            parts = {p: n for p, n in (d.get('parts') or {}).items() if p not in exempt}
            total += sum(parts.values())
            least = max(least, d.get('pixels', 0) // 10000)
            for part, n in parts.items():
                counts[part] = counts.get(part, 0) + n
        picked, covered = [], 0
        for part, n in sorted(counts.items(), key=lambda kv: -kv[1]):
            if covered >= 0.8 * total or n < 0.05 * total or n < least:
                break
            picked.append(part)
            covered += n
        for part in picked:
            table, name = part.split(':', 1)
            keep(look['id'] + '_left' if table == 'l' else look['id'], 'w' if table == 'w' else 'v', name)
    if changed:
        (P.work / 'auto_keep.json').write_text(json.dumps(learned, indent=1, sort_keys=True), encoding='utf-8')
    return changed


def dump_is_stale(P):
    """The newest weapon or SCK Lua, if it changed after the last dump."""
    stamp = P.dump / 'looks.json'
    if not stamp.exists():
        return None
    newest, name = 0, None
    for folder in (P.repo / 'entities' / 'weapons', P.repo / 'gamemode' / 'sck'):
        for f in folder.rglob('*.lua'):
            t = f.stat().st_mtime
            if t > newest:
                newest, name = t, f
    return name if newest > stamp.stat().st_mtime else None


# ==================================================================================================
# Running the game
# ==================================================================================================

class Game:
    """Garry's Mod started for one job (dump or test) with the sck_bake addon, then closed again.
    Only the process it starts is ever stopped."""

    def __init__(self, P, s):
        self.P, self.s = P, s
        self.addon = P.game_dir / 'addons' / 'sck_bake_tool'
        self.data = P.game_dir / 'data' / 'sck_bake'
        self.handle = self.popen = None

    def running_test_games(self):
        try:
            out = subprocess.run(['powershell', '-NoProfile', '-Command',
                                  "Get-CimInstance Win32_Process -Filter \"Name='gmod.exe'\" | ForEach-Object { $_.CommandLine }"],
                                 capture_output=True, text=True, timeout=60).stdout
        except (OSError, subprocess.TimeoutExpired):
            return False
        return '+hostport %d ' % self.s['port'] in out

    def prepare(self, job, models_from=None, data_files=None):
        if self.running_test_games():
            raise SystemExit('A test game on port %d is already running. Close it first (or change port).' % self.s['port'])
        if self.addon.exists():
            shutil.rmtree(self.addon)
        (self.addon / 'lua' / 'autorun').mkdir(parents=True)
        shutil.copy2(TOOL / 'sck_bake.lua', self.addon / 'lua' / 'autorun' / 'sck_bake.lua')
        # The gamemode's own rules, if this PC has them (sck_bake.local.lua, kept out of git).
        if (TOOL / 'sck_bake.local.lua').exists():
            shutil.copy2(TOOL / 'sck_bake.local.lua', self.addon / 'lua' / 'sck_bake_local.lua')
        if models_from:
            for sub in ('models', 'materials'):
                if (models_from / sub).exists():
                    shutil.copytree(models_from / sub, self.addon / sub)
        if self.data.exists():
            shutil.rmtree(self.data)
        self.data.mkdir(parents=True)
        for name, source in (data_files or {}).items():
            shutil.copy2(source, self.data / name)
        job = dict(job, mounts=self.mounts())
        if (self.s.get('season') or '').strip():
            job['season'] = self.s['season'].strip().lower()
        (self.data / 'job.json').write_text(json.dumps(job), encoding='utf-8')
        # No map change during a long test (ZS changes maps after zs_timelimit once a round ends).
        (self.P.game_dir / 'cfg' / 'sck_bake.cfg').write_text('// written by sck_bake, removed after the test\n'
                                                              'zs_timelimit -1\nzs_roundlimit -1\n', encoding='utf-8')

    def mounts(self):
        """The Workshop packs the bake reads, for the game to mount the ones it lacks (a test game
        doesn't download them like a player joining the server does). Linked into the game's
        data/sck_bake_mounts (game.MountGMA only reads inside the game folder), each with a file of
        its own the game checks first."""
        out, folder = [], self.P.game_dir / 'data' / 'sck_bake_mounts'
        for wid in workshop_ids(self.P):
            gma = workshop_gma(self.P, wid)
            if not gma:
                continue
            try:
                sample = next((n for n in gma_index(gma) if n.startswith(('models/', 'materials/'))), None)
            except (OSError, ValueError):
                continue
            if not sample:
                continue
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / (wid + '.gma')
            if not target.exists() or target.stat().st_size != gma.stat().st_size or target.stat().st_mtime < gma.stat().st_mtime:
                if target.exists():
                    target.unlink()
                try:
                    os.link(gma, target)
                except OSError:
                    shutil.copy2(gma, target)
            out.append({'id': wid, 'path': 'data/sck_bake_mounts/%s.gma' % wid, 'sample': sample})
        return out

    def cleanup(self):
        for path in (self.addon, self.data / 'job.json', self.P.game_dir / 'cfg' / 'sck_bake.cfg'):
            try:
                shutil.rmtree(path) if path.is_dir() else path.unlink()
            except OSError:
                pass

    def launch(self, players):
        P, s = self.P, self.s
        gamemode, problem = P.gamemode_name()
        if not gamemode:
            raise SystemExit('Can\'t start the test: ' + problem)
        if problem:
            say('Note: ' + problem)
        if not P.exe:
            raise SystemExit("gmod.exe not found in %s" % P.gmod)
        if steam_running() is False:
            raise SystemExit("Steam isn't running: start it and log in, then run this again (the test game needs it).")
        args = ['-game', str(P.game_dir).replace('\\', '/'), '-multirun', '-windowed', '-w', '1600', '-h', '900', '-novid',
                '-nochromium', '-condebug', '+hostport', str(s['port']), '+clientport', str(s['port'] + 1),
                '+tv_port', str(s['port'] + 2), '+sv_lan', '1', '+maxplayers', str(players), '+lservercfgfile', 'sck_bake.cfg',
                '+gamemode', gamemode] + s['launch_options'].split() + ['+map', s['map']]
        # A gmod.exe started outside Steam reads the install's steam_appid.txt, which can name
        # another game; this tells Steam it's Garry's Mod.
        os.environ['SteamAppId'] = os.environ['SteamGameId'] = '4000'
        if s['hidden_window'] and os.name == 'nt':
            self.handle = hidden_desktop_launch(P.exe, args, P.gmod)
        else:
            self.popen = subprocess.Popen([str(P.exe)] + args, cwd=str(P.gmod))

    def alive(self):
        if self.popen:
            return self.popen.poll() is None
        if self.handle:
            import ctypes
            return ctypes.windll.kernel32.WaitForSingleObject(self.handle, 0) == 0x102
        return False

    def stop(self):
        if self.popen and self.popen.poll() is None:
            self.popen.kill()
        if self.handle:
            import ctypes
            ctypes.windll.kernel32.TerminateProcess(self.handle, 1)
            ctypes.windll.kernel32.CloseHandle(self.handle)
            self.handle = None

    STARTUP = 600  # seconds the game may take to load until it reports READY (mounts, map, other games)
    STEAM_REFUSED = 'The server requires that you be running Steam'
    TRIES = 3

    def run(self, job, until, seconds, players=2, models_from=None, data_files=None):
        """Starts the game with the job, shows its progress, returns the log of this run. seconds
        counts from when the game is loaded (READY), so a slow start doesn't eat the job's time.
        When Steam won't give the game a login ticket, it tries again a little later."""
        for attempt in range(1, self.TRIES + 1):
            text = self.run_once(job, until, seconds, players, models_from, data_files)
            if self.STEAM_REFUSED not in text:
                return text
            if attempt < self.TRIES:
                say('Steam refused the test game a login ticket; trying again in a minute (%d/%d).' % (attempt, self.TRIES))
                time.sleep(60)
        say('Steam kept refusing the test game a login ticket. Is Steam logged in, and is another copy of '
            'Garry\'s Mod (or a program starting many of them) running on this account? Try again when it\'s closed.')
        return text

    def run_once(self, job, until, seconds, players, models_from, data_files):
        log = self.P.game_dir / 'console.log'
        offset = log.stat().st_size if log.exists() else 0
        self.prepare(job, models_from, data_files)
        text, partial = '', ''
        try:
            self.launch(players)
            start = ready = time.time()
            loaded = False
            while time.time() - ready < (seconds if loaded else self.STARTUP):
                time.sleep(2)
                if log.exists():
                    with open(log, 'rb') as f:
                        f.seek(offset)
                        chunk = f.read()
                    offset += len(chunk)
                    partial += chunk.decode('utf-8', 'replace')
                    lines = partial.split('\n')
                    partial = lines.pop()
                    for line in lines:
                        text += line + '\n'
                        if '[SCKBAKE] READY' in line and not loaded:
                            loaded, ready = True, time.time()
                        elif '[SCKBAKE]' in line:
                            say('  game: ' + line.split('[SCKBAKE]', 1)[1].strip())
                    if not loaded and self.STEAM_REFUSED in text:
                        break
                    if re.search(until, '\n'.join(lines)):
                        time.sleep(3)
                        break
                if time.time() - start > 30 and not self.alive():
                    say('The game closed by itself. Is Steam running? See %s' % log)
                    break
            else:
                say('The game took longer than %d s%s; stopped.' % (seconds if loaded else self.STARTUP,
                                                                    '' if loaded else ' to load'))
        finally:
            self.stop()
            time.sleep(1)
            self.cleanup()
        return text


def hidden_desktop_launch(exe, args, cwd):
    """Starts the game on its own desktop, never switched to, so it can't take the mouse, keyboard
    or focus. Returns the process handle."""
    import ctypes
    from ctypes import wintypes

    class STARTUPINFO(ctypes.Structure):
        _fields_ = [('cb', wintypes.DWORD), ('lpReserved', wintypes.LPWSTR), ('lpDesktop', wintypes.LPWSTR),
                    ('lpTitle', wintypes.LPWSTR), ('dwX', wintypes.DWORD), ('dwY', wintypes.DWORD),
                    ('dwXSize', wintypes.DWORD), ('dwYSize', wintypes.DWORD), ('dwXCountChars', wintypes.DWORD),
                    ('dwYCountChars', wintypes.DWORD), ('dwFillAttribute', wintypes.DWORD), ('dwFlags', wintypes.DWORD),
                    ('wShowWindow', wintypes.WORD), ('cbReserved2', wintypes.WORD), ('lpReserved2', ctypes.c_void_p),
                    ('hStdInput', wintypes.HANDLE), ('hStdOutput', wintypes.HANDLE), ('hStdError', wintypes.HANDLE)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [('hProcess', wintypes.HANDLE), ('hThread', wintypes.HANDLE), ('dwProcessId', wintypes.DWORD),
                    ('dwThreadId', wintypes.DWORD)]

    user32 = ctypes.WinDLL('user32', use_last_error=True)
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    user32.CreateDesktopW.restype = wintypes.HANDLE
    user32.CreateDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                      ctypes.c_void_p]
    kernel32.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
                                        wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(STARTUPINFO),
                                        ctypes.POINTER(PROCESS_INFORMATION)]
    name = 'SckBakeGame'
    if not user32.CreateDesktopW(name, None, None, 0, 0x10000000, None):
        raise OSError('CreateDesktop failed: %d' % ctypes.get_last_error())
    si = STARTUPINFO()
    si.cb = ctypes.sizeof(si)
    si.lpDesktop = 'WinSta0\\' + name
    pi = PROCESS_INFORMATION()
    command = ctypes.create_unicode_buffer(subprocess.list2cmdline([str(exe)] + args))
    if not kernel32.CreateProcessW(None, command, None, None, False, 0, None, str(cwd), ctypes.byref(si), ctypes.byref(pi)):
        raise OSError('starting the game failed: %d' % ctypes.get_last_error())
    kernel32.CloseHandle(pi.hThread)
    return pi.hProcess


def lua_errors(text):
    found = []
    for line in text.splitlines():
        if 'LUAERROR' in line or re.search(r'\.lua:\d+: |attempt to ', line):
            line = line.split('[SCKBAKE] LUAERROR', 1)[-1].strip()
            if line and line not in found:
                found.append(line)
    return found


# ==================================================================================================
# Steps
# ==================================================================================================

LOG = None


def say(text=''):
    print(text, flush=True)
    if LOG:
        LOG.write(text + '\n')
        LOG.flush()


def step(text):
    say('')
    say('== ' + text)


def run_entities(P, s, classes):
    """Records in game the props each entity's code builds (a capture point once per type), into
    work/entities, and says per entity which props stay put and which move."""
    if not classes:
        raise SystemExit('Name the entities, e.g. sck_bake.bat entities prop_zapper prop_gunturret_assault')
    step('Recording the props %d entit%s build in game' % (len(classes), 'y' if len(classes) == 1 else 'ies'))
    source = P.game_dir / 'data' / 'sck_bake' / 'entities'
    shutil.rmtree(source, ignore_errors=True)
    game = Game(P, s)
    text = game.run({'mode': 'entities', 'entities': classes}, r'\[SCKBAKE\] ENTITIES DONE', 600)
    for line in lua_errors(text)[:10]:
        say('  Lua error: ' + line)
    target = P.work / 'entities'
    target.mkdir(parents=True, exist_ok=True)
    # This run's recordings replace these entities' old ones (a type that fails now isn't baked from an old one).
    for old in target.glob('*.json'):
        if old.stem.split('.')[0] in classes:
            old.unlink()
    found = sorted(source.glob('*.json')) if source.is_dir() else []
    for path in found:
        shutil.copy2(path, target / path.name)
        capture = json.loads(path.read_text(encoding='utf-8'))
        still, moving, by_code = entity_motion(capture)
        say('  %-44s %d props: %d still, %d moving%s' % (capture['id'], len(still) + len(moving), len(still), len(moving),
                                                     ', %d drawn by its code' % len(by_code) if by_code else ''))
        for name in sorted(moving):
            say('      moves: %s (%s)' % (name, ', '.join(moving[name])))
    if not found:
        raise SystemExit('Nothing was recorded. See %s' % (P.game_dir / 'console.log'))


def run_play(P, s, extra_work):
    """Starts the test game in a window to look around in, with everything in the result drawn
    baked (and the results of the other work folders named, e.g. work_entities). Left running."""
    results = [P.result] + [(Path(w) if Path(w).is_absolute() else TOOL / w) / 'result' for w in extra_work]
    results = [r for r in results if (r / 'sck_bake_manifest.json').exists()]
    if not results:
        raise SystemExit('Nothing baked yet.')
    merged = {}
    for r in results:
        m = json.loads((r / 'sck_bake_manifest.json').read_text(encoding='utf-8'))
        # A later result's group replaces an earlier one of the same name, and with it the earlier
        # test's verdicts on its looks (a look that passes now isn't still rejected from before).
        for group in (m.get('groups') or {}).values():
            for look in group.get('looks') or []:
                (merged.get('rejected') or {}).pop(look.get('id'), None)
        for key, value in m.items():
            if isinstance(value, dict):
                merged.setdefault(key, {}).update(value)
            else:
                merged.setdefault(key, value)
    play_manifest = P.work / 'play_manifest.json'
    play_manifest.write_text(json.dumps(merged), encoding='utf-8')
    step('Starting the game to look around in (%d classes baked)' % len(merged.get('classes', {})))
    game = Game(P, dict(s, hidden_window=False))
    game.prepare({'mode': 'play'}, models_from=results[0], data_files={'manifest.json': play_manifest})
    for r in results[1:]:
        for sub in ('models', 'materials'):
            if (r / sub).exists():
                shutil.copytree(r / sub, game.addon / sub, dirs_exist_ok=True)
    game.launch(8)
    say('  In the game\'s console: bake_give <weapon class>, bake_zombie <zombie class name>, '
        'bake_entity <entity class> (a recorded capture point: <class>.<type>), bake_side to see '
        'SCK and baked side by side on two bots, bake_compare to switch between baked and SCK, '
        'bake_list for every baked class.')
    say('  Close the game when done; the next sck_bake run cleans up after it.')


def entity_motion(capture):
    """Which props of a recorded entity stay put across its frames and which change (and in what)."""
    frames = capture['frames']
    names = set().union(*(f['props'] for f in frames))
    still, moving, by_code = [], {}, []
    for name in sorted(names):
        states = [f['props'].get(name) for f in frames]
        changes = []
        if any(st is None for st in states):
            changes.append('comes and goes')
        states = [st for st in states if st]
        for key in ('pos', 'ang', 'matrix', 'color', 'material', 'model', 'skin', 'noDraw', 'sequence', 'cycle', 'poseParameters'):
            first = json.dumps(states[0].get(key), sort_keys=True)
            if key in ('pos', 'ang'):
                if any(max(abs(a - b) for a, b in zip(states[0][key], st[key])) > 0.01 for st in states[1:]):
                    changes.append(key)
            elif any(json.dumps(st.get(key), sort_keys=True) != first for st in states[1:]):
                changes.append(key)
        if any(st.get('drawnByCode') for st in states):
            by_code.append(name)
        if any(st.get('placedByCode') for st in states[1:]) and 'pos' not in changes and 'ang' not in changes:
            changes.append('placed by code each frame')
        if changes:
            moving[name] = changes
        else:
            still.append(name)
    return still, moving, by_code


def run_dump(P, s):
    step('Reading the weapons from the game (SCK tables, draw order, prop poses, runtime materials)')
    game = Game(P, s)
    text = game.run({'mode': 'dump'}, r'\[SCKBAKE\] (DUMP DONE|FAIL)', 900)
    source = P.game_dir / 'data' / 'sck_bake' / 'dump'
    names = ('looks.json', 'render_order.json', 'poses.json', 'materials.json', 'exists.json')
    if not all((source / n).exists() for n in names):
        for line in lua_errors(text)[:10]:
            say('  Lua error: ' + line)
        raise SystemExit('The dump didn\'t finish. See %s' % (P.game_dir / 'console.log'))
    P.dump.mkdir(parents=True, exist_ok=True)
    for n in names + ('access.json', 'access_server.json'):
        if (source / n).exists():
            shutil.copy2(source / n, P.dump / n)
        elif n.startswith('access'):
            (P.dump / n).unlink(missing_ok=True)
            say('  Note: the game read has no %s; "only accessible weapons" can\'t be worked out' % n)
    shutil.rmtree(source.parent, ignore_errors=True)
    looks = read_dump_looks(P)
    say('  %d looks, %d weapon classes' % (len(looks), sum(len(l['classes']) for l in looks)))


def jobs_for(s, groups=10 ** 9):
    n = s['jobs'] or max(1, min(8, (os.cpu_count() or 4) // 4))
    return max(1, min(n, groups))


def blender_command(P, *args):
    return [str(P.blender), '--background', '--factory-startup', '--quiet', '--offline-mode', '--python-exit-code', '1',
            '--python', str(TOOL_FILE), '--'] + [str(a) for a in args]


def blender_job(P, *args):
    """One short background Blender job; returns its output."""
    r = subprocess.run(blender_command(P, 'worker', *args), capture_output=True, text=True, errors='replace',
                       creationflags=0x08000000 if os.name == 'nt' else 0)
    if r.returncode:
        say('  Blender job %s failed:' % args[0])
        for line in (r.stdout + r.stderr).strip().splitlines()[-8:]:
            say('    ' + line)
    return r.stdout


def run_workers(P, kind, job_path, parts, total=None):
    """Background Blender processes; their progress lines are shown as they come."""
    P.logs.mkdir(parents=True, exist_ok=True)
    flags = 0x00004000 | 0x08000000 if os.name == 'nt' else 0  # below normal priority, no window
    procs = []
    for k in range(parts):
        log = open(P.logs / ('%s_%d.log' % (kind, k)), 'w', encoding='utf-8', errors='replace')
        proc = subprocess.Popen(blender_command(P, 'worker', kind, job_path, k), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, creationflags=flags)
        procs.append((proc, log))
    counter = {'done': 0}
    lock = threading.Lock()

    def pump(proc, log):
        for raw in proc.stdout:
            line = raw.decode('utf-8', 'replace').rstrip()
            log.write(line + '\n')
            if line.startswith('SCK_BAKE_GROUP '):
                with lock:
                    counter['done'] += 1
                    say('  [%d%s] %s' % (counter['done'], '/%d' % total if total else '', line.split(' ', 1)[1]))
            elif line.startswith(('SCK_BAKE_FAIL', 'SCK_BAKE_SPLIT', 'SCK_BAKE_NOTE')):
                say('  ' + line.split(' ', 1)[1] if ' ' in line else line)
        log.close()

    threads = [threading.Thread(target=pump, args=pl, daemon=True) for pl in procs]
    for t in threads:
        t.start()
    try:
        for (proc, _), t in zip(procs, threads):
            proc.wait()
            t.join()
    except BaseException:
        for proc, _ in procs:
            proc.kill()
        raise
    return [proc.returncode for proc, _ in procs]


def run_bake(P, s, recipes):
    step('Baking %d looks in Blender' % len(recipes))
    if not P.blender or not P.blender.exists():
        raise SystemExit('blender.exe not found (set blender in sck_bake.local.ini)')
    content, notes = content_sources(P)
    for n in notes:
        say('  Note: ' + n)
    if P.out.exists():
        shutil.rmtree(P.out)
    P.out.mkdir(parents=True)
    (P.out / 'recipes.json').write_text(json.dumps({'weapons': recipes, 'sourceRoot': str(P.repo)}, indent=1), encoding='utf-8')
    job = {'recipes': str(P.out / 'recipes.json'), 'out': str(P.out), 'dump': str(P.dump), 'content': [[k, str(p)] for k, p in content],
           'options': {k: s[k] for k in ('simplify_view', 'simplify_world', 'merge_flat', 'remove_hidden', 'skins', 'share_parts',
                                          'own_bones', 'view', 'world', 'map_materials', 'folder', 'max_materials',
                                          'max_vertices', 'max_bones', 'max_bodygroups', 'light_groups', 'light_radius')},
           'parts': jobs_for(s)}
    job_path = P.out / 'job.json'
    job_path.write_text(json.dumps(job, indent=1), encoding='utf-8')
    say('  grouping weapons by shape')
    if run_workers(P, 'plan', job_path, 1)[0] or not (P.out / 'plan.json').exists():
        raise SystemExit('Planning failed, see %s' % (P.logs / 'plan_0.log'))
    plan = json.loads((P.out / 'plan.json').read_text(encoding='utf-8'))
    parts = len(plan['parts'])
    say('  %d models to make, %d Blender process%s' % (plan['groups'], parts, '' if parts == 1 else 'es'))
    codes = run_workers(P, 'bake', job_path, parts, plan['groups'])
    # The classes asked for: one that comes out without a model (every part kept in SCK) loses the
    # model an earlier bake gave it (run_result), unless a Blender process stopped early.
    manifest = {'groups': {}, 'classes': {}, 'left': {}, 'issues': [],
                'asked': sorted({c for r in recipes.values() for c in r.get('classes') or [r.get('sourceWeapon')] if c})}
    for k in range(parts):
        part = P.out / ('manifest_%d.json' % k)
        if not part.exists():
            say('  Blender process %d stopped early (exit %s), see %s' % (k, codes[k], P.logs / ('bake_%d.log' % k)))
            manifest['asked'] = []
            continue
        data = json.loads(part.read_text(encoding='utf-8'))
        manifest['groups'].update(data['groups'])
        manifest['classes'].update(data['classes'])
        manifest['left'].update(data.get('left') or {})
        manifest['issues'] += data['issues']
    unique = {}
    for issue in manifest['issues']:
        key = json.dumps(issue, sort_keys=True)
        unique.setdefault(key, dict(issue, count=0))['count'] += 1
    manifest['issues'] = list(unique.values())
    manifest['failed'] = plan.get('failed', [])
    (P.out / 'manifest.json').write_text(json.dumps(manifest, indent=1), encoding='utf-8')
    for issue in manifest['issues']:
        say('  Note: %s %s (%d x)' % (issue['kind'], issue.get('path') or issue.get('model') or '', issue['count']))
    say('  %d models for %d classes' % (len(manifest['groups']), len(manifest['classes'])))
    return manifest


def run_compile(P, s):
    step('Compiling with studiomdl')
    if P.compiled.exists():
        shutil.rmtree(P.compiled)
    P.compiled.mkdir(parents=True)
    search = [P.game_dir, P.gmod / 'garrysmod']
    (P.compiled / 'gameinfo.txt').write_text(
        '"GameInfo"\n{\n\tgame "sck_bake"\n\tFileSystem\n\t{\n\t\tSteamAppId 4000\n\t\tSearchPaths\n\t\t{\n\t\t\tgame |gameinfo_path|.\n'
        + ''.join('\t\t\tgame "%s"\n' % p for p in search) + '\t\t}\n\t}\n}\n', encoding='utf-8')
    qcs = sorted(P.out.rglob('*.qc'))

    def one(qc):
        r = subprocess.run([str(P.studiomdl), '-game', str(P.compiled), '-nop4', '-nox360', str(qc)], capture_output=True,
                           text=True, errors='replace', creationflags=0x08000000 if os.name == 'nt' else 0)
        return qc, r.stdout + r.stderr

    failed, patched = 0, [0, 0]
    with ThreadPoolExecutor(jobs_for(s) * 2) as pool:
        for qc, output in pool.map(one, qcs):
            if 'Completed' not in output:
                failed += 1
                say('  COMPILE FAILED %s' % qc.name)
                for line in output.strip().splitlines()[-6:]:
                    say('    ' + line)
                continue
            done, total = patch_tangents(P, qc)
            patched[0] += done
            patched[1] += total
            patch_flags(P, qc)
    say('  %d of %d models compiled' % (len(qcs) - failed, len(qcs)))
    if patched[1]:
        say('  the parts\' own tangents copied to %d of %d vertices' % tuple(patched))


def patch_flags(P, qc):
    """Adds the material flags the bake worked out (model_flags, the .flags.json beside the QC) to
    the compiled model's header."""
    side = qc.with_name(qc.stem + '.flags.json')
    name = re.search(r'\$modelname "([^"]+)"', qc.read_text(encoding='ascii'))
    if not side.exists() or not name:
        return
    mdl = P.compiled / 'models' / name.group(1)
    if not mdl.exists():
        return
    data = bytearray(mdl.read_bytes())
    flags = struct.unpack_from('<i', data, MDL_FLAGS_OFFSET)[0] | json.loads(side.read_text(encoding='utf-8'))['flags']
    struct.pack_into('<i', data, MDL_FLAGS_OFFSET, flags)
    mdl.write_bytes(bytes(data))


def patch_tangents(P, qc):
    """Writes the parts' own tangents (mesh_rows, the .tangents.json beside the QC) into the compiled
    VVD in place of the ones studiomdl worked out. Vertices are matched by position and uv, then the
    closest normal. Returns (vertices given their tangent, vertices in the model)."""
    import numpy as np
    side = qc.with_name(qc.stem + '.tangents.json')
    name = re.search(r'\$modelname "([^"]+)"', qc.read_text(encoding='ascii'))
    if not side.exists() or not name:
        return 0, 0
    vvd = P.compiled / 'models' / (name.group(1)[:-4] + '.vvd')
    if not vvd.exists():
        return 0, 0
    lookup = {}
    for e in json.loads(side.read_text(encoding='utf-8')):
        lookup.setdefault(uv_key(e[0:3], e[6], 1 - e[7]), []).append(e)
    data = bytearray(vvd.read_bytes())
    vertices, tangents, start = vvd_arrays(bytes(data))
    if tangents is None:
        return 0, len(vertices)
    out = np.array(tangents)
    done = 0
    for i, v in enumerate(vertices):
        found = near_lookup(lookup, v['pos'], v['uv'][0], v['uv'][1])
        if not found:
            continue
        n = v['normal']
        best = max(found, key=lambda e: e[3] * n[0] + e[4] * n[1] + e[5] * n[2])
        out[i] = best[8:12]
        done += 1
    data[start:start + out.size * 4] = out.astype('<f4').tobytes()
    vvd.write_bytes(bytes(data))
    return done, len(vertices)


def model_files(folder, piece_model):
    stem = Path(piece_model).stem
    return [folder / (stem + ext) for ext in ('.mdl', '.vvd', '.dx90.vtx')]


def run_result(P, s, manifest):
    """work/result: the finished models, generated materials and sck_bake_manifest.json."""
    step('Collecting the result')
    folder = s['folder']
    target = P.result
    old = None
    if s['add'] and (target / 'sck_bake_manifest.json').exists():
        old = json.loads((target / 'sck_bake_manifest.json').read_text(encoding='utf-8'))
    elif target.exists():
        shutil.rmtree(target)
    (target / 'models' / folder).mkdir(parents=True, exist_ok=True)
    built = P.compiled / 'models' / folder
    # A class with nothing left to bake (every part kept in SCK) gets no model: SCK draws it.
    gone = {c for c, v in manifest['classes'].items()
            if v['look'] >= len((manifest['groups'].get(v['group']) or {}).get('looks', []))}
    gone |= set(manifest.pop('asked', [])) - set(manifest['classes'])
    manifest['classes'] = {c: v for c, v in manifest['classes'].items() if c not in gone}
    gone_left = {c for c, v in (manifest.get('left') or {}).items()
                 if v['look'] >= len((manifest['groups'].get(v['group']) or {}).get('looks', []))}
    if 'left' in manifest:
        manifest['left'] = {c: v for c, v in manifest['left'].items() if c not in gone_left}
    manifest['groups'] = {g: e for g, e in manifest['groups'].items() if e.get('looks')}
    for gid, entry in manifest['groups'].items():
        mats = target / 'materials' / 'models' / folder / gid.lower()
        if mats.exists():
            shutil.rmtree(mats)
        for piece in entry.get('pieces', []):
            for f in model_files(built, piece['model']):
                if f.exists():
                    shutil.copy2(f, target / 'models' / folder / f.name)
    if (P.out / 'materials').exists():
        shutil.copytree(P.out / 'materials', target / 'materials', dirs_exist_ok=True)
    if old:
        classes = {c: v for c, v in dict(old['classes'], **manifest['classes']).items() if c not in gone}
        left = {c: v for c, v in dict(old.get('left') or {}, **manifest.get('left', {})).items() if c not in gone_left}
        for c in set(manifest['classes']) | gone:
            if c not in manifest.get('left', {}):
                left.pop(c, None)  # baked again without a left hand
        groups = dict(old['groups'], **manifest['groups'])
        used = {c['group'] for c in classes.values()} | {c['group'] for c in left.values()}
        for gid in list(groups):
            if gid not in used:
                for piece in groups[gid].get('pieces', []):
                    for f in model_files(target / 'models' / folder, piece['model']):
                        f.unlink(missing_ok=True)
                shutil.rmtree(target / 'materials' / 'models' / folder / gid.lower(), ignore_errors=True)
                del groups[gid]
            else:
                for k, look in enumerate(groups[gid]['looks']):
                    owner = left if look.get('hand') == 'left' else classes
                    look['classes'] = [c for c in look['classes'] if owner.get(c, {}).get('group') == gid and owner[c]['look'] == k]
        # Looks baked again are tested again; the others keep their test verdict.
        # A look with nothing left to bake (every part kept in SCK) has no model to reject.
        again = {l['id'] for g in manifest['groups'].values() for l in g['looks']}
        present = {l['id'] for g in groups.values() for l in g['looks'] if l.get('classes')}
        rejected = {k: v for k, v in (old.get('rejected') or {}).items() if k not in again and k in present}
        manifest = dict(manifest, groups=groups, classes=classes, left=left, issues=old.get('issues', []) + manifest['issues'],
                        rejected=rejected)
    manifest['folder'] = folder
    (target / 'sck_bake_manifest.json').write_text(json.dumps(manifest, indent=1), encoding='utf-8')
    say('  %s' % target)
    return manifest


def write_addon(P):
    """Makes work/result an addon that draws the baked models in game: the in-game half of the tool
    (which only draws, installed like this) and the manifest it reads, with the looks the test
    rejected marked, plus an addon.json for gmad. Written after every test, so it's always current."""
    path = P.result / 'sck_bake_manifest.json'
    if not path.exists():
        return
    manifest = json.loads(path.read_text(encoding='utf-8'))
    runtime = {k: manifest[k] for k in ('folder', 'groups', 'classes', 'left', 'rejected') if k in manifest}
    text = json.dumps(runtime, separators=(',', ':'))
    level = 1
    while (']' + '=' * level + ']') in text:
        level += 1
    lua = P.result / 'lua'
    (lua / 'autorun').mkdir(parents=True, exist_ok=True)
    (lua / 'sck_bake').mkdir(parents=True, exist_ok=True)
    shutil.copy2(TOOL / 'sck_bake.lua', lua / 'autorun' / 'sck_bake.lua')
    (lua / 'sck_bake' / 'manifest.lua').write_text(
        '-- Made by sck_bake: the baked models and what SCK still draws.\nreturn [%s[%s]%s]\n' % ('=' * level, text, '=' * level),
        encoding='utf-8')
    addon_json = P.result / 'addon.json'
    if not addon_json.exists():
        addon_json.write_text(json.dumps({'title': 'SCK baked weapon models', 'type': 'model', 'tags': [],
                                          'ignore': ['sck_bake_manifest.json']}, indent=1), encoding='utf-8')


def run_sizes(P, manifest, quiet=False):
    """What players download per model: .mdl .vvd .dx90.vtx and the generated materials, raw and
    LZMA-compressed like a Workshop .gma."""
    if not quiet:
        step('Sizes (what players download, raw and compressed)')
    folder = manifest.get('folder', 'sck_bake')
    rows = []
    for gid, entry in manifest['groups'].items():
        files = []
        for piece in entry.get('pieces', []):
            files += model_files(P.result / 'models' / folder, piece['model'])
        mats = P.result / 'materials' / 'models' / folder / gid.lower()
        files += sorted(mats.glob('*.vmt')) if mats.exists() else []
        files = [f for f in files if f.exists()]
        if not files:
            continue
        raw = sum(f.stat().st_size for f in files)
        packed = sum(len(lzma.compress(f.read_bytes(), preset=6)) for f in files)
        classes = sum(len(l['classes']) for l in entry['looks'])
        rows.append({'group': gid, 'raw': raw, 'packed': packed, 'looks': len(entry['looks']), 'classes': classes,
                     'triangles': entry.get('triangles', 0), 'pieces': len(entry.get('pieces', []))})
    rows.sort(key=lambda r: -r['packed'])
    if not quiet:
        for r in rows:
            say('  %-24s %6.0f KB -> %5.0f KB compressed  %6d triangles  %2d looks  %3d classes%s' % (
                r['group'], r['raw'] / 1024, r['packed'] / 1024, r['triangles'], r['looks'], r['classes'],
                '  %d pieces' % r['pieces'] if r['pieces'] > 1 else ''))
        if rows:
            raw, packed = sum(r['raw'] for r in rows), sum(r['packed'] for r in rows)
            say('  TOTAL %d models for %d classes: %.1f MB -> %.1f MB compressed, %.0f KB per model' % (
                len(rows), sum(r['classes'] for r in rows), raw / 2 ** 20, packed / 2 ** 20, packed / 1024 / len(rows)))
    return rows


def test_list(manifest, s, only=None):
    """One test per look (its first class), or one per model."""
    tests = []
    for gid, entry in manifest['groups'].items():
        first = next((l['classes'][0] for l in entry['looks'] if l['classes']), None)
        model_wanted = only is None or any(l['id'] in only for l in entry['looks'] if l['classes'])
        for k, look in enumerate(entry['looks']):
            wanted = only is None or look['id'] in only or (look.get('swaps') and model_wanted)
            if not wanted or not (look['classes'] or (look.get('swaps') and first)) or look.get('hand') == 'left':
                continue  # an akimbo weapon's left hand is in its right hand's shots
            test = {'class': look['classes'][0] if look['classes'] else first, 'tag': re.sub(r'[^a-z0-9_]+', '_', look['id'].lower()),
                    'group': gid, 'moving': bool(look.get('view', {}).get('moving') or look.get('world', {}).get('moving')),
                    'keys': look.get('testKeys') or None}
            if look.get('swaps'):
                # An extra skin: the first class's weapon with the materials swapped on its SCK parts.
                test.update(look=k, swaps=look['swaps'])
            tests.append(test)
            if s['test_each'] == 'model':
                break
    return tests


def run_test(P, s, manifest, only=None, shots=True, perf=False, merge=False):
    """The in-game comparison. merge: these looks are tested again; the earlier results of the other
    looks stay (screenshots, test.json)."""
    tests = test_list(manifest, s, only) if shots else []
    previous = None
    if merge and (P.work / 'test.json').exists():
        previous = json.loads((P.work / 'test.json').read_text(encoding='utf-8'))
    perf_class = None
    if perf:
        perf_class = s['perf_weapon'] or (tests[0]['class'] if tests else next(iter(manifest['classes']), None))
        if perf_class not in manifest['classes']:
            raise SystemExit('The render-time test weapon %s isn\'t in the last result.' % perf_class)
    if not tests and not perf_class:
        say('Nothing to test.')
        return
    step('In-game test: %d weapon%s%s' % (len(tests), '' if len(tests) == 1 else 's',
                                         ', render-time test with %d bots' % s['bots'] if perf_class else ''))
    tags = {t['tag'] for t in tests}
    if P.shots.exists() and previous is None:
        shutil.rmtree(P.shots)
    elif P.shots.exists():
        for f in [*P.shots.glob('*.*'), *(P.shots / 'diff').glob('*.*')]:
            if f.name.split('.', 1)[0] in tags:
                f.unlink()
    P.shots.mkdir(parents=True, exist_ok=True)
    shot_dir = P.game_dir / 'data' / 'sck_bake' / 'shots'
    # If the game closes partway (a crash), the look it was on is noted and the looks after it are
    # tested in a new game, so one bad weapon doesn't cost the rest their test.
    remaining, texts = list(tests), []
    for attempt in range(4):
        job = {'mode': 'test', 'looks': remaining, 'perf': {'class': perf_class, 'bots': s['bots']} if perf_class and not attempt else None}
        if s['spot'].strip():
            job['spot'] = [float(v) for v in s['spot'].replace(',', ' ').split()[:3]]
        # (Counted from when the game has loaded; each look's shots are drawn three times, see capture_ids.)
        seconds = 120 + len(remaining) * 14 + sum(4 for t in remaining if t['keys']) + (200 if job['perf'] else 0)
        say('  this takes about %d minutes' % math.ceil(seconds / 60))
        text = Game(P, s).run(job, r'\[SCKBAKE\] DONE', seconds, players=max(4, s['bots'] + 4) if job['perf'] else 4,
                              models_from=P.result, data_files={'manifest.json': P.result / 'sck_bake_manifest.json'})
        for f in [f for pattern in ('*.png', '*.ids.*.json') for f in shot_dir.glob(pattern)] if shot_dir.exists() else []:
            shutil.move(str(f), str(P.shots / f.name))
        shutil.rmtree(P.game_dir / 'data' / 'sck_bake', ignore_errors=True)
        started = re.findall(r'\[SCKBAKE\] LOOK \d+/\d+ (\S+)', text)
        if re.search(r'\[SCKBAKE\] DONE', text) or not started:
            texts.append(text)
            break
        # The looks started before the last one are done (the game picks its own order: zombie
        # classes last); the last one was running when it closed.
        done = {}
        for cls in started[:-1]:
            done[cls] = done.get(cls, 0) + 1
        left, crashed = [], None
        for t in remaining:
            if done.get(t['class'], 0) > 0:
                done[t['class']] -= 1
            elif crashed is None and t['class'] == started[-1]:
                crashed = t
            else:
                left.append(t)
        if crashed:
            for f in P.shots.glob(crashed['tag'] + '.*'):
                f.unlink()
            text += '\n[SCKBAKE] CRASHED %s\n' % crashed['tag']
        texts.append(text)
        remaining = left
        if not remaining:
            break
        say('  the game closed while testing %s; testing the %d looks left in a new game' % (
            crashed['class'] if crashed else started[-1], len(remaining)))
    text = '\n'.join(texts)
    perf_rows = [dict(zip(('mode', 'guns_ms', 'frame_ms', 'frames', 'bot_guns'), m.groups()))
                 for m in re.finditer(r'\[SCKBAKE\] PERF (\w+) ([\d.]+) ([\d.]+) (\d+) (\d+)', text)]
    errors = lua_errors(text)
    say('  comparing the screenshots')
    blender_job(P, 'images', P.shots)
    diffs = json.loads((P.shots / 'diffs.json').read_text(encoding='utf-8')) if (P.shots / 'diffs.json').exists() else {}
    result = {'tests': tests, 'perf': perf_rows, 'perfWeapon': perf_class, 'errors': errors, 'diffs': diffs,
              'finished': bool(re.search(r'\[SCKBAKE\] DONE', text)), 'when': time.strftime('%Y-%m-%d %H:%M')}
    if previous:
        result.update(tests=[t for t in previous.get('tests', []) if t['tag'] not in tags] + tests,
                      diffs=dict({k: v for k, v in previous.get('diffs', {}).items() if k.rsplit('.', 1)[0] not in tags}, **diffs),
                      errors=previous.get('errors', []) + [e for e in errors if e not in previous.get('errors', [])],
                      perf=previous.get('perf') or perf_rows, perfWeapon=previous.get('perfWeapon') or perf_class,
                      finished=previous.get('finished', True) and result['finished'])
    (P.work / 'test.json').write_text(json.dumps(result, indent=1), encoding='utf-8')
    reject_failed(P, s, tests, diffs, text)
    if perf_rows:
        say('  Render time with %s bots (ms per frame):' % s['bots'])
        for r in perf_rows:
            say('    %-6s gun drawing %6s   whole frame %6s' % (r['mode'], r['guns_ms'], r['frame_ms']))
    worst = worst_shots(diffs)
    if worst:
        looks = {l['id']: l for g in manifest['groups'].values() for l in g['looks']}
        by_tag = {re.sub(r'[^a-z0-9_]+', '_', i.lower()): l for i, l in looks.items()}
        say('  SCK vs baked, same frame (each weapon\'s worst shot: clearly / slightly different pixels, mean):')
        for tag, shot, d in worst:
            note = difference_note(d, by_tag.get(tag, {'id': tag}), looks)
            say('    %-26s %-6s %7.3f%%  %7.3f%%  %6.3f%s' % (tag, shot, d['changed'], d['slight'], d['mean'],
                                                         '   (%s)' % note if note else ''))
    for e in errors[:20]:
        say('  Lua error: ' + e)
    if not result['finished']:
        say('  The test didn\'t finish; the report shows what it got.')
    say('  %d screenshots, %d Lua errors' % (len(list(P.shots.glob('*.jpg'))), len(errors)))


def reject_failed(P, s, tests, diffs, text):
    """Looks whose test shows more difference than max_difference, or no screenshots at all, are
    marked rejected in the result manifest: the game keeps drawing them with SCK. A look tested
    again and passing loses its mark."""
    path = P.result / 'sck_bake_manifest.json'
    if not path.exists() or not tests:
        return
    manifest = json.loads(path.read_text(encoding='utf-8'))
    rejected = manifest.setdefault('rejected', {})
    # Parts weapon code changed beyond what the bake follows (FALLBACK: while playing; MISMATCH: the
    # live table already differs from the one read, so the model would never be drawn). Every such
    # part, per class and mode: learn_keeps keeps them in SCK on the next try.
    code_changed, mismatched = {}, set()
    for m in re.finditer(r'\[SCKBAKE\] (FALLBACK|MISMATCH) (\S+) (\w): (?:its part|weapon code changed part) (.+?)'
                         r"(?: isn't what was baked|, SCK draws it)", text):
        kind, cls, mode, part = m.groups()
        parts = code_changed.setdefault(cls, {}).setdefault(mode, [])
        if part not in parts:
            parts.append(part)
        if kind == 'MISMATCH':
            mismatched.add(cls)
    changed_by_code = manifest.setdefault('codeChanged', {})
    crashed_tags = set(re.findall(r'\[SCKBAKE\] CRASHED (\S+)', text))
    missing = set(re.findall(r'\[SCKBAKE\] MISSING (\S+)', text))
    looks = {l['id']: l for g in manifest['groups'].values() for l in g['looks']}
    by_tag = {re.sub(r'[^a-z0-9_]+', '_', i.lower()): l for i, l in looks.items()}
    for test in tests:
        look = by_tag.get(test['tag'], {})
        look_id = look.get('id', test['tag'])
        if test['class'] in code_changed:
            changed_by_code[look_id] = {k: sorted(v) for k, v in code_changed[test['class']].items()}
        else:
            changed_by_code.pop(look_id, None)
        if test['class'] in mismatched:
            rejected[look_id] = {'why': "the weapon's live SCK table differs from the one read (%s): code builds or "
                                        "swaps it" % ', '.join(code_changed[test['class']].get('v', []) +
                                                               code_changed[test['class']].get('w', []))}
            continue
        shots = {k.rsplit('.', 1)[1]: d for k, d in diffs.items() if k.rsplit('.', 1)[0] == test['tag']}
        # What counts: not SCK's black-lighting glitch, nor map-material parts (counted_difference).
        counted = {shot: counted_difference(d, look, looks) for shot, d in shots.items()}
        worst = max(counted.items(), key=lambda kv: kv[1]) if counted else None
        # A match only means something if the shots show the baked parts (an entity whose code drew
        # nothing, or a camera that missed it, matches perfectly on an empty floor).
        shown = [d['shownPixels'] for d in shots.values() if 'shownPixels' in d]
        if test['class'] in missing:
            rejected[look_id] = {'why': "the game has no %s now: the weapons changed after they were read, bake "
                                        "again with --refresh" % test['class']}
        elif test['tag'] in crashed_tags:
            rejected[look_id] = {'why': 'the game closed while testing it'}
        elif worst is None:
            rejected[look_id] = {'why': 'no screenshots from the test'}
        elif shown and max(shown) < 400:
            rejected[look_id] = {'why': 'its baked parts hardly show in the test\'s shots (%d pixels at most): not judged' % max(shown)}
        elif worst[1] > s['max_difference']:
            rejected[look_id] = {'why': '%s: %.3f%% of pixels clearly different' % (worst[0], worst[1]),
                                 'shot': worst[0], 'changed': worst[1]}
        else:
            rejected.pop(look_id, None)
            continue
        if test['class'] in code_changed:
            rejected[look_id]['note'] = 'it also fell back to SCK while drawing'
    path.write_text(json.dumps(manifest, indent=1), encoding='utf-8')
    if rejected:
        say('  %d look%s rejected (more than %g%% different), left to SCK: %s' % (
            len(rejected), '' if len(rejected) == 1 else 's', s['max_difference'], ', '.join(sorted(rejected)[:12]) +
            (' ...' if len(rejected) > 12 else '')))


def worst_shots(diffs):
    """Per look, its shot with the most clearly different pixels; worst looks first."""
    by_look = {}
    for key, d in diffs.items():
        tag, shot = key.rsplit('.', 1)
        if tag not in by_look or d['changed'] > by_look[tag][1]['changed']:
            by_look[tag] = (shot, d)
    return sorted(((tag, shot, d) for tag, (shot, d) in by_look.items()), key=lambda r: -r[2]['changed'])


def owners_of(shots, name, sck, baked, changed, pixels):
    """(Blender job) Which SCK part each differing pixel belongs to, from the test's part-colour
    redraws (sck_bake.lua capture_ids): a pixel that redraw changed is a part's, and its colour (one
    channel at full, so a uniform tone scale can't confuse them) says whose.
    A part SCK draws black all over where the bake draws it lit is SCK's lighting glitch (its prop
    lit from a point inside a wall, e.g. a far $illumposition): not copied, so its pixels don't
    count against the bake ('glitch').
    Returns {'parts': {"v:name": pixels}, 'glitch': {...}, 'changedPixels': n, 'unowned': n,
    'real': % of pixels clearly different outside glitch parts}, or {} without the redraws."""
    import numpy as np
    tag, kind = name.rsplit('.', 1)
    index_path = shots / ('%s.ids.%s.json' % (tag, kind))
    if not index_path.exists():
        return {}
    passes = json.loads(index_path.read_text(encoding='utf-8'))
    counts, glitch, light, owned = {}, {}, {}, np.zeros(changed.shape, bool)
    shown = np.zeros(changed.shape, bool)  # pixels any baked part shows on (how much the shot sees of them)
    for p, entries in enumerate(passes, 1):
        path = shots / ('%s.ids%d.%s.png' % (tag, p, kind))
        if not path.exists():
            continue
        img, c, w, h = pixels(path)
        if c.shape == sck.shape and entries:
            rgb = c[..., :3]
            bright = rgb.max(axis=2)
            # Part pixels show as different from the SCK shot; differing pixels are matched in any case
            # (a part whose own colour is a palette colour, like a pure red crystal, looks the same).
            drawn = ((np.abs(rgb - sck[..., :3]).max(axis=2) > 8 / 255) | changed) & (bright > 40 / 255)
            if drawn.any():
                colour = rgb[drawn] / bright[drawn][:, None]
                palette = np.array([e[2:5] for e in entries], np.float32) / 255
                palette /= palette.max(axis=1, keepdims=True)
                # Part colours come out exact (flat, unlit, lossless); anything else there (what shows
                # where a hidden kept part was, blended edges) belongs to no part.
                distance = ((colour[:, None, :] - palette[None, :, :]) ** 2).sum(axis=2)
                nearest = distance.argmin(axis=1)
                nearest[distance[np.arange(len(nearest)), nearest] > 0.003] = -1
                owner = np.full(changed.shape, -1, np.int32)
                owner[drawn] = nearest
                shown |= owner >= 0
                sck_bright, baked_bright = sck[..., :3].max(axis=2), baked[..., :3].max(axis=2)
                for k in np.unique(owner[owner >= 0]):
                    mine = owner == k
                    key = '%s:%s' % (entries[int(k)][0], entries[int(k)][1])
                    bad = int((mine & changed & ~owned).sum())
                    if not bad:
                        continue
                    dark = sck_bright[mine]
                    light[key] = [round(float(dark.mean()), 4), round(float(baked_bright[mine].mean()), 4)]
                    if dark.mean() < 3 / 255 and (dark < 6 / 255).mean() > 0.95 and baked_bright[mine].mean() > 15 / 255:
                        glitch[key] = glitch.get(key, 0) + bad
                    else:
                        counts[key] = counts.get(key, 0) + bad
                    owned |= mine & changed
        bpy.data.images.remove(img)
        path.unlink()
    index_path.unlink()
    total = changed.size
    return {'parts': dict(sorted(counts.items(), key=lambda kv: -kv[1])), 'glitch': glitch, 'light': light,
            'changedPixels': int(changed.sum()), 'unowned': int((changed & ~owned).sum()), 'pixels': int(total),
            'shownPixels': int(shown.sum()),
            'real': round((int(changed.sum()) - sum(glitch.values())) / total * 100, 3)}


def counted_difference(d, look, looks):
    """A shot's clearly different pixels that count against the bake, in %: not SCK's lighting glitch
    (owners_of, excused_parts), nor parts with a map material baked with its real texture on purpose
    (their pixels; without part owners, a look with such parts isn't held against at all)."""
    value = d.get('real', d.get('changed', 0))
    if not d.get('pixels'):
        return 0.0 if look.get('mapMaterials') else value
    excused = excused_parts(d, look, looks)
    return round(value - sum(n for p, n in (d.get('parts') or {}).items() if p in excused) / d['pixels'] * 100, 3)


def difference_note(d, look, looks):
    """What of a shot's difference doesn't count, for the report: '' when everything counts."""
    glitch = sorted(set(d.get('glitch') or {}) | (excused_parts(d, look, looks) - map_parts_of(look, looks)))
    mapped = sorted(p for p in map_parts_of(look, looks) if p in (d.get('parts') or {}))
    if not glitch and not mapped:
        return ''
    why = (['SCK\'s lighting glitch on ' + ', '.join(glitch)] if glitch else []) + \
        (['map materials on ' + ', '.join(mapped)] if mapped else [])
    return '%s not counted: %.3f%% counts' % ('; '.join(why), counted_difference(d, look, looks))


def excused_parts(d, look, looks):
    """The parts of a shot whose differing pixels don't count against the bake: map-material parts
    baked with their real texture on purpose, and parts the engine lights from a point far from them
    (a model's $illumposition, which SCK's scale doesn't shrink: 'farLit') that SCK drew clearly
    darker than the bake. That is SCK's lighting glitch (a tree branch or lamp post drawn dark or
    black), which the bake doesn't copy."""
    out = map_parts_of(look, looks)
    left = looks.get(look['id'] + '_left') or {}
    far = ({'v:' + n for n in (look.get('farLit') or {}).get('v', [])} | {'w:' + n for n in (look.get('farLit') or {}).get('w', [])}
           | {'l:' + n for n in (left.get('farLit') or {}).get('v', [])})
    for key, (sck, baked) in (d.get('light') or {}).items():
        if key in far and sck < 0.6 * baked:
            out.add(key)
    return out


def map_parts_of(look, looks):
    """The "v:name"/"w:name"/"l:name" keys of a look's parts with map materials (see counted_difference)."""
    left = looks.get(look['id'] + '_left') or {}
    return ({'v:' + n for n in look.get('mapParts', {}).get('v', [])} | {'w:' + n for n in look.get('mapParts', {}).get('w', [])}
            | {'l:' + n for n in left.get('mapParts', {}).get('v', [])})


def compare_shots(shots):
    """(Blender job) Changed pixels between each SCK and baked screenshot, a difference image, and
    every shot as JPEG (the PNGs are big). Writes diffs.json."""
    import numpy as np
    shots = Path(shots)
    diffs = {}
    (shots / 'diff').mkdir(exist_ok=True)

    def pixels(path):
        img = bpy.data.images.load(str(path))
        w, h = img.size
        px = np.empty(w * h * 4, np.float32)
        img.pixels.foreach_get(px)
        return img, px.reshape(h, w, 4), w, h

    def save(name, arr, w, h, path):
        # The game's screenshots carry alpha (low on the viewmodel and HUD); a JPEG would be
        # multiplied by it and come out black there, so every pixel is made opaque first.
        arr = arr.reshape(h, w, 4).copy()
        arr[..., 3] = 1
        img = bpy.data.images.new(name, w, h)
        img.pixels.foreach_set(arr.ravel())
        img.filepath_raw = str(path)
        img.file_format = 'JPEG'
        img.save()
        bpy.data.images.remove(img)

    for sck in sorted(shots.glob('*.sck.*.png')):
        baked = sck.with_name(sck.name.replace('.sck.', '.baked.'))
        name = sck.stem.replace('.sck.', '.')
        again = sck.with_name(sck.name.replace('.sck.', '.sck2.'))
        if baked.exists():
            ia, a, w, h = pixels(sck)
            ib, b, w2, h2 = pixels(baked)
            if (w, h) == (w2, h2):
                # Brightness difference per pixel, 0-255. "changed": clearly visible (over 40);
                # "slight": anything over 8 (shading noise and up).
                weights = np.array([0.299, 0.587, 0.114], np.float32)
                lum = np.abs(a[..., :3] - b[..., :3]) @ weights * 255
                # Where SCK drawn twice in the same frame differs from itself (an effect only the
                # first redraw shows, weapon code that draws differently each call), the shot can't
                # judge the bake: those pixels don't count.
                noise = np.zeros(lum.shape, bool)
                if again.exists():
                    ic, c, w3, h3 = pixels(again)
                    if (w3, h3) == (w, h):
                        noise = np.abs(a[..., :3] - c[..., :3]) @ weights * 255 > 8
                    bpy.data.images.remove(ic)
                    again.unlink()
                lum[noise] = 0
                changed = lum > 40
                diffs[name] = {'changed': round(float(changed.mean()) * 100, 3), 'slight': round(float((lum > 8).mean()) * 100, 3),
                               'mean': round(float(lum.mean()), 3), 'noise': round(float(noise.mean()) * 100, 3)}
                diffs[name].update(owners_of(shots, name, a, b, changed, pixels))
                out = a.copy()
                out[..., :3] *= 0.35
                out[changed] = (1, 0.15, 0.1, 1)
                save('diff', out, w, h, shots / 'diff' / (name + '.jpg'))
            for img, arr, path in ((ia, a, sck), (ib, b, baked)):
                save('shot', arr, img.size[0], img.size[1], path.with_suffix('.jpg'))
                bpy.data.images.remove(img)
                path.unlink()
    for leftover in [*shots.glob('*.ids*.png'), *shots.glob('*.ids.*.json')]:
        leftover.unlink()  # part colours of a shot without its pair
    for png in shots.glob('*.png'):
        img = bpy.data.images.load(str(png))
        w, h = img.size
        px = np.empty(w * h * 4, np.float32)
        img.pixels.foreach_get(px)
        save('shot', px, w, h, png.with_suffix('.jpg'))
        bpy.data.images.remove(img)
        png.unlink()
    (shots / 'diffs.json').write_text(json.dumps(diffs, indent=1), encoding='utf-8')


# ==================================================================================================
# Report
# ==================================================================================================

def write_report(P, s):
    path = P.result / 'sck_bake_manifest.json'
    if not path.exists():
        return None
    manifest = json.loads(path.read_text(encoding='utf-8'))
    sizes = {r['group']: r for r in run_sizes(P, manifest, quiet=True)}
    test = json.loads((P.work / 'test.json').read_text(encoding='utf-8')) if (P.work / 'test.json').exists() else {}
    tested = {t['tag']: t for t in test.get('tests', [])}
    diffs = test.get('diffs', {})
    e = html.escape
    out = ['<!doctype html><meta charset="utf-8"><title>SCK bake report</title><style>',
           'body{font:14px/1.45 system-ui,sans-serif;margin:24px auto;max-width:1400px;padding:0 16px;background:#16181c;color:#e6e6e6}',
           'h1{font-size:22px}h2{font-size:17px;margin:28px 0 8px;border-top:1px solid #333;padding-top:16px}',
           'table{border-collapse:collapse}td,th{padding:3px 10px;text-align:left;border-bottom:1px solid #2a2d33}',
           '.muted{color:#999}.warn{color:#f0b35a}.err{color:#ff7a6b}.shots{display:grid;grid-template-columns:repeat(3,1fr);gap:6px}',
           '.shots img{width:100%;display:block;border-radius:4px}.shots figure{margin:0}.shots figcaption{font-size:12px;color:#aaa}',
           'details{margin:6px 0}summary{cursor:pointer}code{background:#24272d;padding:1px 4px;border-radius:3px}a{color:#8ab4ff}',
           '</style>', '<h1>SCK bake report</h1>']
    total_raw = sum(r['raw'] for r in sizes.values())
    total_packed = sum(r['packed'] for r in sizes.values())
    out.append('<p>%d models for %d weapon classes, %.1f MB (%.1f MB compressed). Files: <code>%s</code></p>' % (
        len(manifest['groups']), len(manifest['classes']), total_raw / 2 ** 20, total_packed / 2 ** 20, e(str(P.result))))
    if test:
        out.append('<p class="muted">In-game test %s: %d weapons%s.</p>' % (
            e(test.get('when', '')), len(test.get('tests', [])), '' if test.get('finished') else ' <span class="warn">(didn\'t finish)</span>'))
    if test.get('perf'):
        out.append('<h2>Render time (%s bots holding %s)</h2><table><tr><th>Guns drawn</th><th>Gun drawing ms/frame</th>'
                   '<th>Whole frame ms</th></tr>' % (s['bots'], e(test.get('perfWeapon') or '')))
        for r in test['perf']:
            out.append('<tr><td>%s</td><td>%s</td><td>%s</td></tr>' % (e(r['mode']), e(r['guns_ms']), e(r['frame_ms'])))
        out.append('</table>')
    if diffs:
        out.append('<h2>SCK vs baked, same frame</h2><p class="muted">Each weapon\'s worst screenshot. Both pictures are '
                   'drawn in the same frame, so animation, time and ammo are identical: what differs is the bake.</p>'
                   '<table><tr><th>Look</th><th>Worst shot</th><th>Clearly different</th><th>Slightly</th><th>Mean /255</th></tr>')
        looks = {l['id']: l for g in manifest['groups'].values() for l in g['looks']}
        by_tag = {re.sub(r'[^a-z0-9_]+', '_', i.lower()): l for i, l in looks.items()}
        for tag, shot, d in worst_shots(diffs):
            note = difference_note(d, by_tag.get(tag, {'id': tag}), looks)
            out.append('<tr><td>%s</td><td>%s</td><td>%.3f%%%s</td><td>%.3f%%</td><td>%.3f</td></tr>' % (
                e(tag), e(shot), d['changed'], ' <span class="muted">(%s)</span>' % e(note) if note else '',
                d['slight'], d['mean']))
        out.append('</table>')
    if manifest.get('rejected'):
        out.append('<h2 class="warn">Rejected: left to SCK (%d)</h2><p class="muted">These looks differed from SCK by more than '
                   'max_difference in the in-game test, so the game keeps drawing them with SCK.</p><ul>' % len(manifest['rejected']))
        for look_id, why in sorted(manifest['rejected'].items()):
            tag = re.sub(r'[^a-z0-9_]+', '_', look_id.lower())
            parts = (diffs.get('%s.%s' % (tag, why.get('shot'))) or {}).get('parts') or {}
            owners = ', '.join('%s %d px' % kv for kv in list(parts.items())[:5])
            out.append('<li>%s: %s%s%s</li>' % (e(look_id), e(why.get('why', '')), (' (%s)' % e(why['note'])) if why.get('note') else '',
                                              '<br><span class="muted">on parts: %s</span>' % e(owners) if owners else ''))
        out.append('</ul>')
    if test.get('errors'):
        out.append('<h2 class="err">Lua errors during the test</h2><pre>%s</pre>' % e('\n'.join(test['errors'])))
    if manifest.get('issues') or manifest.get('failed'):
        out.append('<h2>Notes</h2><ul>')
        for f in manifest.get('failed', []):
            out.append('<li class="err">Not baked: %s (%s)</li>' % (e(f['id']), e(f['error'])))
        for i in manifest.get('issues', []):
            out.append('<li>%s <code>%s</code> &times;%d</li>' % (e(i['kind']), e(i.get('path') or i.get('model') or ''), i.get('count', 1)))
        out.append('</ul>')
    out.append('<h2>Models</h2>')
    for gid, entry in sorted(manifest['groups'].items()):
        size = sizes.get(gid)
        out.append('<h2>%s</h2><p class="muted">%s%d triangles, %d piece%s, %d look%s</p>' % (
            e(gid), '%.0f KB (%.0f KB compressed), ' % (size['raw'] / 1024, size['packed'] / 1024) if size else '',
            entry.get('triangles', 0), len(entry.get('pieces', [])), '' if len(entry.get('pieces', [])) == 1 else 's',
            len(entry['looks']), '' if len(entry['looks']) == 1 else 's'))
        for look in entry['looks']:
            tag = re.sub(r'[^a-z0-9_]+', '_', look['id'].lower())
            out.append('<details%s><summary><b>%s</b> (skin %d) <span class="muted">%s</span></summary>' % (
                ' open' if tag in tested else '', e(look['id']), look.get('skin', 0), e(', '.join(look['classes']))))
            for mode in ('view', 'world'):
                info = look.get(mode) or {}
                if not info.get('baked'):
                    out.append('<p class="warn">%s: not baked (%s), SCK draws it as before</p>' % (mode, e(str(info.get('notBaked')))))
                else:
                    if info.get('keepWhy'):
                        out.append('<p>%s: left to SCK: %s</p>' % (mode, e(', '.join('%s (%s)' % kv for kv in sorted(info['keepWhy'].items())))))
                    if info.get('moving'):
                        out.append('<p>%s: moved by weapon code, baked on bones that follow it: %s</p>' % (mode, e(', '.join(info['moving']))))
            if tag in tested:
                for shot in ('draw1', 'draw2', 'draw3', 'idle', 'third', 'front', 'act1', 'act2', 'act3', 'key1', 'key2', 'key3', 'keyed'):
                    key = '%s.%s' % (tag, shot)
                    if not (P.shots / ('%s.sck.%s.jpg' % (tag, shot))).exists():
                        continue
                    d = diffs.get(key) or {}
                    out.append('<p class="muted">%s: %s%% of pixels clearly different, %s%% slightly, mean difference %s/255</p>'
                               '<div class="shots">' % (shot, d.get('changed', '?'), d.get('slight', '?'), d.get('mean', '?')))
                    for label, name in (('SCK', '%s.sck.%s.jpg' % (tag, shot)), ('baked', '%s.baked.%s.jpg' % (tag, shot)),
                                        ('differences', 'diff/%s.jpg' % key)):
                        out.append('<figure><a href="shots/%s"><img loading="lazy" src="shots/%s"></a><figcaption>%s</figcaption></figure>'
                                   % (e(name), e(name), label))
                    out.append('</div>')
            out.append('</details>')
    report = P.work / 'report.html'
    report.write_text('\n'.join(out), encoding='utf-8')
    return report


# ==================================================================================================
# Commands
# ==================================================================================================

HELP = """SCK bake. Double-click sck_bake.bat for the menu, or:

  sck_bake.bat bake WEAPONS [options]   bake, compile, size report, in-game comparison, report
  sck_bake.bat dump                     read the weapons from the game again (after weapon/SCK changes)
  sck_bake.bat test [WEAPONS]           compare the last result in game (default: all of it)
  sck_bake.bat perf [CLASS]             render-time test with bots on the last result
  sck_bake.bat sizes                    size report of the last result
  sck_bake.bat report                   write and open the report of the last result
  sck_bake.bat list WEAPONS             which looks and classes a selection covers
  sck_bake.bat check                    check paths, Blender, SourceIO and content
  sck_bake.bat entities CLASSES         record which props entities build in code, and which move
  sck_bake.bat play [WORK FOLDERS]      play with everything baked (plus other work folders' results)
  sck_bake.bat install-sourceio ZIP     install the SourceIO add-on into Blender

WEAPONS: classes (weapon_zs_rifle), base classes (bring their upgrade branches and quality
tiers), wildcards (weapon_zs_*shotgun*), all, or @file.txt with one per line. Entities with
SCK of their own (prop_example, projectile_grenade_frag) count too (setting: entities).

Options (each one also lives in sck_bake.ini; the command line wins):
"""


def build_parser():
    p = argparse.ArgumentParser(prog='sck_bake.bat', add_help=False, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('command', nargs='?', default='menu')
    p.add_argument('weapons', nargs='*')
    for o in OPTIONS:
        flag = '--' + o.key.replace('_', '-')
        if isinstance(o.default, bool):
            p.add_argument(flag, dest=o.key, action=argparse.BooleanOptionalAction, default=None, help=o.help)
        else:
            p.add_argument(flag, dest=o.key, type=type(o.default), default=None, choices=o.choices, help=o.help)
    p.add_argument('--keep', action='append', default=[], metavar='CLASS:PART,PART', help='Leave these parts to SCK.')
    p.add_argument('--force-bake', action='append', default=[], metavar='CLASS:PART,PART',
                   help='Bake parts the tool would leave to SCK because code changes them (* = all).')
    p.add_argument('--skip', action='append', default=[], metavar='CLASS', help='Don\'t bake this weapon.')
    p.add_argument('--refresh', action='store_true', help='Read the weapons from the game again first.')
    p.add_argument('-h', '--help', action='store_true')
    return p


def options_help():
    lines = []
    for section in ('bake', 'steps', 'test', 'paths'):
        for o in OPTIONS:
            if o.section == section:
                flag = '--' + o.key.replace('_', '-')
                if isinstance(o.default, bool):
                    flag = '--[no-]' + o.key.replace('_', '-')
                lines.append('  %-26s %s (now: %s)' % (flag, o.help, o.show(o.default) if o.default != '' else 'automatic'))
    lines.append('  %-26s %s' % ('--keep CLASS:PART,..', 'Leave these parts to SCK.'))
    lines.append('  %-26s %s' % ('--force-bake CLASS:PART,..', 'Bake parts left to SCK because code changes them (* = all).'))
    lines.append('  %-26s %s' % ('--skip CLASS', "Don't bake this weapon."))
    lines.append('  %-26s %s' % ('--refresh', 'Read the weapons from the game again first.'))
    return '\n'.join(lines)


def settings_from(args):
    s, rules = read_settings()
    for o in OPTIONS:
        value = getattr(args, o.key, None)
        if value is not None:
            s[o.key] = value
    for text in args.keep:
        cls, _, parts = text.partition(':')
        add_rule(rules, cls, 'keep', parts, 'command line')
    for text in args.force_bake:
        cls, _, parts = text.partition(':')
        add_rule(rules, cls, 'bake', parts, 'command line')
    for cls in args.skip:
        add_rule(rules, cls, 'skip', 'yes', 'command line')
    return s, rules


def ensure_dump(P, s, refresh):
    stale = dump_is_stale(P)
    if refresh or read_dump_looks(P) is None:
        run_dump(P, s)
    elif stale:
        say('Note: %s changed after the last read of the game; run with --refresh (or menu 6) if the weapons changed.'
            % stale.relative_to(P.repo))


def cmd_bake(P, s, rules, wanted, refresh):
    if not wanted:
        raise SystemExit('Which weapons? e.g. sck_bake.bat bake weapon_zs_rifle   (or "all")')
    ensure_dump(P, s, refresh)
    recipes, missing = select_looks(P, read_dump_looks(P), wanted, rules, s['only_accessible'], s['entities'])
    for m in missing:
        say('Note: no SCK weapon "%s" in the game' % m)
    if not recipes:
        raise SystemExit('Nothing to bake.')
    started = time.time()
    manifest = run_bake(P, s, recipes)
    run_compile(P, s)
    manifest = run_result(P, s, manifest)
    run_sizes(P, manifest)
    if s['test'] or s['perf']:
        only = {r['id'] for r in recipes.values()}
        run_test(P, s, manifest, only=only, shots=s['test'], perf=s['perf'])
        if s['test']:
            retry_rejected(P, s, recipes)
    elif (P.work / 'test.json').exists():
        (P.work / 'test.json').unlink()
    write_addon(P)
    report = write_report(P, s)
    say('')
    say('Done in %d minutes. Report: %s' % (math.ceil((time.time() - started) / 60), report))
    say('The result, ready as an addon (models, materials and the Lua that draws them): %s' % P.result)


def retry_rejected(P, s, recipes):
    """Rejected looks get up to auto_keep more tries: the parts their differing pixels belong to stay
    in SCK (learn_keeps), and they are baked and tested again with the rest. Every look sharing a
    model with one of them is baked again too (the model changes). A look rejected on its pictures
    with no part to keep (giantcarrot is one part) is tested once more as it is: a shot caught at an
    unlucky moment of a swing can fail once and pass the next time."""
    reshot = set()
    for attempt in range(1, s['auto_keep'] + 1):
        changed = learn_keeps(P, s)
        if not (P.work / 'test.json').exists():
            return
        manifest = last_manifest(P)
        test = json.loads((P.work / 'test.json').read_text(encoding='utf-8'))
        ids = {re.sub(r'[^a-z0-9_]+', '_', l['id'].lower()): l['id'] for g in manifest['groups'].values() for l in g['looks']}
        tested = {ids.get(t['tag'], t['tag']) for t in test.get('tests', [])}
        lone = {i for i, r in manifest.get('rejected', {}).items()
                if 'shot' in r and i in tested and i not in changed and i not in reshot}
        reshot |= lone
        if not changed:
            if lone:
                step('Try %d of %d: %d look%s tested again as %s: %s' % (
                    attempt, s['auto_keep'], len(lone), '' if len(lone) == 1 else 's',
                    'it is' if len(lone) == 1 else 'they are', ', '.join(sorted(lone))))
                run_test(P, dict(s, add=True), manifest, only=lone, merge=True)
            return
        group_of = {l['id']: gid for gid, g in manifest['groups'].items() for l in g['looks']}
        again = {l['id'] for gid in {group_of[i] for i in changed if i in group_of}
                 for l in manifest['groups'][gid]['looks'] if not l.get('swaps')}
        again |= {i + '_left' for i in again} | {i[:-len('_left')] for i in again if i.endswith('_left')}
        learned = read_auto_keep(P)
        redo = {k: dict(r, autoKeep=learned.get(r['id']) or {}) for k, r in recipes.items() if r['id'] in again}
        if not redo:
            return
        step('Try %d of %d: %d look%s keep in SCK the parts that looked different or that code changed' % (
            attempt, s['auto_keep'], len(changed), '' if len(changed) == 1 else 's'))
        for i in sorted(changed):
            say('  %s: %s' % (i, ', '.join('%s %s' % ({'v': 'view', 'w': 'world'}[k], ', '.join(v))
                                          for k, v in sorted(learned[i].items()))))
        again_s = dict(s, add=True)
        manifest = run_bake(P, again_s, redo)
        run_compile(P, again_s)
        if lone:
            say('  tested again as they are: %s' % ', '.join(sorted(lone)))
        manifest = run_result(P, again_s, manifest)
        run_test(P, again_s, manifest, only={r['id'] for r in redo.values()} | lone, merge=True)


def last_manifest(P):
    path = P.result / 'sck_bake_manifest.json'
    if not path.exists():
        raise SystemExit('Nothing baked yet.')
    return json.loads(path.read_text(encoding='utf-8'))


def steam_running():
    """True/False on Windows (the test game needs Steam), None where it can't be told."""
    if os.name != 'nt':
        return None
    try:
        out = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq steam.exe', '/NH'], capture_output=True, text=True,
                             timeout=20, creationflags=subprocess.CREATE_NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return 'steam.exe' in out.lower()


def cmd_check(P, s):
    step('Checking the setup')
    ok = True
    for problem in P.problems:
        say('  PROBLEM ' + problem)
        ok = False
    if steam_running() is False:
        say('  NOTE Steam isn\'t running: start it and log in before baking (the test game needs it)')
    say('  repo        %s' % P.repo)
    say('  gmod        %s' % P.gmod)
    say('  game folder %s' % P.game_dir)
    say('  studiomdl   %s' % P.studiomdl)
    say('  blender     %s' % P.blender)
    say('  work        %s' % P.work)
    gamemode, problem = P.gamemode_name()
    say('  gamemode    %s%s' % (gamemode or '-', '  (%s)' % problem if problem else ''))
    if not gamemode:
        ok = False
    # The test map: loose in the game's maps folders or an addon folder (a Workshop pack may hold it
    # too, which can't be seen from here).
    bsp = 'maps/%s.bsp' % s['map']
    places = [P.game_dir / bsp, P.game_dir / 'download' / bsp] + [a / bsp for a in (P.game_dir / 'addons').glob('*') if a.is_dir()]
    if any(p.is_file() for p in places):
        say('  test map    %s' % s['map'])
    else:
        say('  NOTE test map %s not found in %s\\maps (fine if a Workshop pack has it; otherwise set "map" in '
            'sck_bake.local.ini, or the test game closes by itself)' % (s['map'], P.game_dir))
    if P.blender.is_file():
        found = re.search(r'SOURCEIO (\S+)', blender_job(P, 'check'))
        version = found.group(1) if found else 'missing'
        if version == 'missing':
            say('  PROBLEM SourceIO add-on not installed in Blender (see README.md, or: sck_bake.bat install-sourceio ZIP)')
            ok = False
        else:
            say('  SourceIO    %s%s' % (version, '' if version == SOURCEIO_TESTED else '  (tested with %s)' % SOURCEIO_TESTED))
    content, notes = content_sources(P)
    say('  content the bake reads, in order:')
    for kind, path in content:
        say('    %-3s %s' % (kind, path))
    for n in notes:
        say('  NOTE ' + n)
    looks = read_dump_looks(P)
    if looks is None:
        say('  game dump   none yet (the first bake reads the game)')
    else:
        say('  game dump   %d looks, %d classes, %s' % (len(looks), sum(len(l['classes']) for l in looks),
                                                       time.strftime('%Y-%m-%d %H:%M', time.localtime((P.dump / 'looks.json').stat().st_mtime))))
        stale = dump_is_stale(P)
        if stale:
            say('  NOTE %s changed after the dump: refresh it (dump)' % stale.relative_to(P.repo))
    say('')
    say('  All good.' if ok else '  Fix the problems above (paths go in sck_bake.local.ini, see README.md).')
    return ok


def cmd_install_sourceio(P, path):
    path = Path(path).resolve()
    if not path.is_file():
        raise SystemExit('%s not found. Download the SourceIO release zip from https://github.com/REDxEYE/SourceIO/releases' % path)
    out = blender_job(P, 'install-sourceio', path)
    say('SourceIO installed.' if 'SOURCEIO_INSTALLED' in out else 'Installing SourceIO failed (is it the release zip?).')


def worker_check():
    import addon_utils
    mod = next((m for m in addon_utils.modules() if m.__name__ == 'SourceIO'), None)
    print('SOURCEIO', '.'.join(map(str, getattr(mod, 'bl_info', {}).get('version', ()))) if mod else 'missing', flush=True)


def worker_install_sourceio(path):
    import addon_utils
    bpy.ops.preferences.addon_install(filepath=str(path), overwrite=True)
    addon_utils.modules_refresh()
    if addon_utils.enable('SourceIO', default_set=False, persistent=False) is not None:
        print('SOURCEIO_INSTALLED', flush=True)


def run_command(argv):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.help or args.command == 'help':
        say(HELP + options_help())
        return
    s, rules = settings_from(args)
    P = Paths(s)
    if args.command == 'install-sourceio':
        return cmd_install_sourceio(P, ' '.join(args.weapons))
    P.logs.mkdir(parents=True, exist_ok=True)
    global LOG
    if LOG:
        LOG.close()
    LOG = open(P.logs / 'last_run.log', 'w', encoding='utf-8')
    command = args.command
    if command == 'check':
        cmd_check(P, s)
        return
    if P.problems:
        for problem in P.problems:
            say('PROBLEM ' + problem)
        raise SystemExit('Fix the paths first (sck_bake.bat check).')
    if command == 'bake':
        cmd_bake(P, s, rules, args.weapons, args.refresh)
    elif command == 'dump':
        run_dump(P, s)
    elif command == 'entities':
        run_entities(P, s, expand_wanted(args.weapons))
    elif command == 'play':
        run_play(P, s, args.weapons)
    elif command == 'list':
        ensure_dump(P, s, args.refresh)
        recipes, missing = select_looks(P, read_dump_looks(P), args.weapons or ['all'], rules, s['only_accessible'], s['entities'])
        for r in sorted(recipes.values(), key=lambda r: r['id']):
            say('  %-28s %s' % (r['id'], ', '.join(r['classes'])))
        for m in missing:
            say('  no SCK weapon "%s" in the game' % m)
        say('%d looks, %d classes' % (len(recipes), sum(len(r['classes']) for r in recipes.values())))
    elif command in ('test', 'perf'):
        manifest = last_manifest(P)
        only = None
        if command == 'test' and args.weapons:
            wanted = expand_wanted(args.weapons)
            only = {l['id'] for g in manifest['groups'].values() for l in g['looks']
                    if any(fnmatch(f, w) for c in l['classes'] for f in family(c) for w in wanted)}
        if command == 'perf' and args.weapons:
            s['perf_weapon'] = args.weapons[0]
        run_test(P, s, manifest, only=only, shots=command == 'test', perf=command == 'perf' or s['perf'])
        write_addon(P)
        say('Report: %s' % write_report(P, s))
    elif command == 'sizes':
        run_sizes(P, last_manifest(P))
    elif command == 'report':
        report = write_report(P, s)
        if not report:
            raise SystemExit('Nothing baked yet.')
        say('Report: %s' % report)
        os.startfile(str(report))
    else:
        raise SystemExit('Unknown command "%s". sck_bake.bat help lists them.' % command)


MENU = """
 SCK bake          settings: sck_bake.ini   (sck_bake.bat help lists every option)

  1  Bake weapons
  2  Bake every SCK weapon
  3  Compare the last result in game
  4  Render-time test (bots)
  5  Size report of the last result
  6  Read the weapons from the game again (after weapon or SCK changes)
  7  Show which weapons a selection covers
  8  Check the setup
  9  Open the report
  0  Quit
"""


def ask(prompt):
    try:
        return input(prompt).replace('ï»¿', '').strip()
    except EOFError:
        return '0'


def menu():
    while True:
        say(MENU)
        choice = ask(' Choose: ')
        argv = None
        if choice == '1':
            weapons = ask(' Weapons (classes, base classes, wildcards like weapon_zs_*rifle*, @list.txt): ')
            if not weapons:
                continue
            extra = ask(' Extra options, or Enter for the settings in sck_bake.ini (e.g. --no-test --simplify-view 0): ')
            argv = ['bake'] + weapons.split() + extra.split()
        elif choice == '2':
            say(' Every SCK weapon: about %s. Tip: --test-each model tests one look per model.' % 'an hour or more')
            extra = ask(' Extra options, or Enter: ')
            argv = ['bake', 'all'] + extra.split()
        elif choice == '3':
            argv = ['test'] + ask(' Weapons to compare (Enter = everything in the last result): ').split()
        elif choice == '4':
            argv = ['perf'] + ask(' Weapon class for the bots (Enter = the first baked): ').split()
        elif choice in ('5', '6', '8', '9'):
            argv = [{'5': 'sizes', '6': 'dump', '8': 'check', '9': 'report'}[choice]]
        elif choice == '7':
            argv = ['list'] + ask(' Weapons: ').split()
        elif choice in ('0', 'q', ''):
            return
        if argv:
            try:
                run_command(argv)
            except SystemExit as stop:
                if stop.code not in (None, 0):
                    say(str(stop.code))
            except KeyboardInterrupt:
                say('Stopped.')
            except Exception:
                traceback.print_exc()


# ==================================================================================================
# The bake (runs inside background Blender processes)
# ==================================================================================================

class B:
    """The bake's state in one worker process."""
    opt = {}
    out = None
    source = None
    folder = 'sck_bake'
    orders = {}
    poses = {}
    runtime_materials = {}
    cm = None
    issues = []
    models = {}
    vmts = {}
    stats = {'sourceTriangles': 0}
    vm_bones = {}
    code_cache = {}
    in_game = {'models': {}, 'materials': {}}
    mat_cache = {}
    tangents = {}  # smd_key -> the vertex's own tangent, turned like SCK draws it (mesh_rows)
    light_cache = {}
    flag_cache = {}
    part_light = {}
    blend_parts = set()  # parts SCK draws see-through by their colour's alpha (bake_group)  # (bone, part) -> where SCK lights it, in the bone's frame (part_rows)


def smd_key(co, n, uv):
    """A vertex as written to the SMD: position, normal and uv (studiomdl stores the uv's v flipped)."""
    return (round(co[0], 3), round(co[1], 3), round(co[2], 3), round(n[0], 2), round(n[1], 2), round(n[2], 2),
            round(uv[0], 3), round(uv[1], 3))


def worker_setup(job):
    import addon_utils
    if addon_utils.enable('SourceIO', default_set=False, persistent=False) is None:
        raise SystemExit('SourceIO add-on not found in Blender (sck_bake.bat check)')
    global ContentManager, VPKContentProvider, LooseFilesContentProvider, ContentProvider, TinyPath, MemoryBuffer
    global import_model, put_into_collections, ModelOptions, MdlV49, MdlV44
    from SourceIO.library.shared.content_manager import ContentManager
    from SourceIO.library.shared.content_manager.provider import ContentProvider
    from SourceIO.library.shared.content_manager.providers.vpk_provider import VPKContentProvider
    from SourceIO.library.shared.content_manager.providers.loose_files import LooseFilesContentProvider
    from SourceIO.library.utils.tiny_path import TinyPath
    from SourceIO.library.utils.file_utils import MemoryBuffer
    from SourceIO.blender_bindings.models import import_model
    from SourceIO.blender_bindings.models.common import put_into_collections
    from SourceIO.blender_bindings.operators.import_settings_base import ModelOptions
    from SourceIO.library.models.mdl.v49.mdl_file import MdlV49
    from SourceIO.library.models.mdl.v44.mdl_file import MdlV44

    B.opt = job['options']
    B.folder = B.opt['folder']
    B.out = Path(job['out'])
    dump = Path(job['dump'])
    B.orders = json.loads((dump / 'render_order.json').read_text(encoding='utf-8'))
    B.poses = json.loads((dump / 'poses.json').read_text(encoding='utf-8'))
    B.runtime_materials = json.loads((dump / 'materials.json').read_text(encoding='utf-8'))
    exists = dump / 'exists.json'
    B.in_game = json.loads(exists.read_text(encoding='utf-8')) if exists.exists() else {'models': {}, 'materials': {}}
    recipe = json.loads(Path(job['recipes']).read_text(encoding='utf-8'))
    B.source = Path(recipe['sourceRoot'])
    bpy.types.Scene.TextureCachePath = bpy.props.StringProperty(default='')
    bpy.ops.object.select_all(action='SELECT')
    bpy.ops.object.delete(use_global=False)

    providers = []
    for kind, path in job['content']:
        if kind == 'dir':
            providers.append(LooseFilesContentProvider(TinyPath(path)))
        elif kind == 'vpk':
            providers.append(VPKContentProvider(TinyPath(path)))
        elif kind == 'gma':
            providers.append(gma_provider(Path(path)))
    cm = ContentManager()
    for provider in providers:
        cm.add_child(provider)
    # A list, so the first provider that has a file wins, like the game's search order.
    cm.children = cm.priority_list = providers
    B.cm = cm
    return recipe


def gma_provider(path):
    """A Workshop .gma read in place (only its index is loaded; files are read when asked for)."""

    class GmaFiles(ContentProvider):
        def __init__(self, filepath):
            super().__init__(TinyPath(str(filepath)))
            self.index = gma_index(filepath)
            self.file = str(filepath)

        def key(self, filepath):
            return str(filepath).replace('\\', '/').lower()

        def check(self, filepath):
            return self.key(filepath) in self.index

        def find_file(self, filepath):
            entry = self.index.get(self.key(filepath))
            if entry is None:
                return None
            with open(self.file, 'rb') as f:
                f.seek(entry[0])
                return MemoryBuffer(f.read(entry[1]))

        def get_relative_path(self, filepath):
            return None

        def get_provider_from_path(self, filepath):
            return self if self.check(filepath) else None

        def get_steamid_from_asset(self, asset_path):
            return self.steam_id if self.check(asset_path) else None

        def glob(self, pattern):
            return iter([(name, self.find_file(name)) for name in self.index if fnmatch(name, pattern)])

        @property
        def root(self):
            return self.filepath.parent

        @property
        def name(self):
            return self.filepath.stem

        @property
        def steam_id(self):
            return SteamAppId.GARRYS_MOD

    from SourceIO.library.shared.app_id import SteamAppId
    return GmaFiles(path)


def find(path):
    return B.cm.find_file(TinyPath(path.lower().replace('\\', '/')))


def read(path):
    buffer = find(path)
    if buffer is None:
        raise ValueError('Missing original file: ' + path)
    buffer.seek(0)
    return buffer


def native_mdl(path):
    raw = read(path)
    version = struct.unpack_from('<i', raw.read(), 4)[0]
    raw.seek(0)
    return (MdlV49 if version >= 49 else MdlV44).from_buffer(raw)


def load(path):
    """Imports a model once (its bind-pose meshes; drawn_pose moves them to how the game draws them)."""
    key = path.lower()
    if key in B.models:
        return B.models[key]
    before = set(bpy.data.objects)
    options = ModelOptions.default()
    options.scale = 1
    options.import_textures = False
    options.create_flex_drivers = False
    options.import_physics = False
    options.import_animations = False
    for ext in ('.mdl', '.vvd', '.dx90.vtx'):
        read(path[:-4] + ext)
    container = import_model(TinyPath(key), read(path), B.cm, options)
    put_into_collections(container, 'Original_' + Path(path).stem, bodygroup_grouping=False)
    native = native_mdl(path)
    B.models[key] = {'container': container, 'imported': [o for o in bpy.data.objects if o not in before], 'native': native,
                     'skinFamilies': [[str(getattr(m, 'name', m)) for m in g] for g in native.skin_groups],
                     'materialPaths': list(native.materials_paths), 'tangents': vvd_tangents(path)}
    # Each material as the engine finds it: the model's $cdmaterials folders in order, the first that
    # has the vmt. (SourceIO keeps the bare name when it can't place it; a baked model with that bare
    # name would pick up whatever materials/<name>.vmt some pack has: the Orange's glossy orange.)
    natives = {str(getattr(n, 'name', n)).replace('\\', '/').lower(): str(getattr(n, 'name', n)) for n in native.materials}
    for o in B.models[key]['imported']:
        o['sck_model'] = key
        for m in getattr(getattr(o, 'data', None), 'materials', None) or []:
            if m is None:
                continue
            bare = re.sub(r'\.\d{3}$', '', m.name).replace('\\', '/').lower()
            name = natives.get(bare) or next((n for k, n in natives.items() if k[:63] == bare[:63]), None)
            if name:
                m['full_path'] = engine_material(B.models[key]['materialPaths'], name, str(m.get('full_path', m.name)))
    return B.models[key]


def engine_material(folders, name, fallback):
    """Where the engine finds a model's material: the first of its $cdmaterials folders that has it."""
    base = name.replace('\\', '/').strip('/')
    for folder in folders or ['']:
        candidate = (folder.replace('\\', '/').strip('/') + '/' + base).strip('/').lower()
        if find('materials/' + candidate + '.vmt') is not None:
            return candidate
    return fallback


VVD_VERTEX = [('weights', '<f4', 3), ('bones', 'u1', 3), ('count', 'u1'), ('pos', '<f4', 3), ('normal', '<f4', 3), ('uv', '<f4', 2)]


def vvd_arrays(data, lod0=False):
    """A VVD's vertices and tangents, in the file's own order: (vertices, tangents or None, tangent
    data offset). A model with LODs keeps them all in one list and a fixup table says which entries
    each LOD uses; lod0: just LOD 0's, through that table (the first entries aren't all LOD 0's)."""
    import numpy as np
    header = struct.unpack_from('<16i', data, 0)
    count, fixups, fixup_start, vertex_start, tangent_start = header[4], header[12], header[13], header[14], header[15]
    ranges = [struct.unpack_from('<3i', data, fixup_start + 12 * k) for k in range(fixups)]
    total = max([count] + [src + n for _, src, n in ranges])
    vertices = np.frombuffer(data, np.dtype(VVD_VERTEX), total, vertex_start)
    tangents = np.frombuffer(data, '<f4', total * 4, tangent_start).reshape(total, 4) if tangent_start > 0 else None
    if lod0 and ranges:
        index = np.concatenate([np.arange(src, src + n) for lod, src, n in ranges if lod >= 0])
        vertices = vertices[index]
        tangents = tangents[index] if tangents is not None else None
    elif not ranges:
        vertices = vertices[:count]
        tangents = tangents[:count] if tangents is not None else None
    return vertices, tangents, tangent_start


def uv_key(position, u, v):
    return tuple(round(float(x), 3) for x in (position[0], position[1], position[2], u, v))


def near_lookup(table, position, u, v):
    """table[uv_key(...)], also trying the neighbouring key for a value that sits right at a rounding
    boundary: the same number read two ways (the importer's 1 - v turned back, a float written to an
    SMD and compiled) can land either side of it."""
    values = [float(x) for x in (position[0], position[1], position[2], u, v)]
    keys = [tuple(round(x, 3) for x in values)]
    for i, x in enumerate(values):
        frac = x * 1000 - math.floor(x * 1000)
        if abs(frac - 0.5) < 0.02:
            other = (math.floor(x * 1000) + (1 if frac < 0.5 else 0)) / 1000
            keys += [k[:i] + (round(other, 3),) + k[i + 1:] for k in keys]
    out = []
    for k in keys:
        out += table.get(k, [])
    return out


def vvd_tangents(path):
    """The model's own tangents by bind-pose position and uv (the file's v): {key: [(normal, (x, y, z, w))]}.
    Studiomdl recomputes tangents from the mesh it is given, and under a non-uniform scale that frame
    isn't the one the engine draws SCK's prop with (the prop's own tangents turned by the scale matrix):
    bump-mapped parts would shade differently. The bake writes these into the compiled model instead."""
    try:
        vertices, tangents, _ = vvd_arrays(read(path[:-4] + '.vvd').read(), lod0=True)
    except (ValueError, struct.error):
        return {}
    if tangents is None:
        return {}
    out = {}
    for v, t in zip(vertices, tangents):
        out.setdefault(uv_key(v['pos'], v['uv'][0], v['uv'][1]), []).append(
            (Vector([float(x) for x in v['normal']]), tuple(float(x) for x in t)))
    return out


def forget_models():
    """Clears the imported models once the scene gets big (Blender slows down with thousands of objects)."""
    if len(bpy.data.objects) < 400:
        return
    bpy.data.batch_remove(list(bpy.data.objects))
    for data in (bpy.data.meshes, bpy.data.armatures, bpy.data.materials, bpy.data.actions, bpy.data.collections):
        bpy.data.batch_remove(list(data))
    B.models.clear()


def bone_matrix(position, quat):
    """A Source bone's local matrix (quaternion x, y, z, w)."""
    x, y, z, w = (float(v) for v in quat)
    n = math.sqrt(x * x + y * y + z * z + w * w)
    x, y, z, w = x / n, y / n, z / n, w / n
    px, py, pz = (float(v) for v in position)
    return Matrix(((1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w), px),
                   (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w), py),
                   (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y), pz),
                   (0, 0, 0, 1)))




def native_bind(native):
    """Every bone's bind matrix in model space: the inverse of the MDL's poseToBone, which is what
    the engine skins vertices with. The default pose (each bone's position and rotation, see
    native_rest) can differ from it, on player models above all."""
    rest = native_rest(native)
    out = {}
    for bone in native.bones:
        p = getattr(bone, 'pose_to_bone', None)
        if p is None:
            out[bone.name] = rest[bone.name]
            continue
        rows = [[float(x) for x in row] for row in p.transpose()]  # SourceIO keeps it transposed
        out[bone.name] = Matrix((rows[0], rows[1], rows[2], (0, 0, 0, 1))).inverted()
    return out


def native_rest(native):
    """Every bone's default pose in model space (its position and rotation chained)."""
    world = {}
    for bone in native.bones:
        parent = native.bones[bone.parent_id].name if bone.parent_id >= 0 else None
        world[bone.name] = (world[parent] if parent else Matrix.Identity(4)) @ bone_matrix(bone.position, bone.quat)
    return world


def skin_material(component, path, skin):
    skin = int(skin or 0)
    families = component.get('skinFamilies') or []
    if skin <= 0 or skin >= len(families):
        return path
    name = path.replace('\\', '/').split('/')[-1].lower()
    first = [e.replace('\\', '/').split('/')[-1].lower() for e in families[0]]
    if name not in first:
        return path
    replacement = families[skin][first.index(name)].replace('\\', '/')
    for folder in component.get('materialPaths') or ['']:
        candidate = (folder.replace('\\', '/').strip('/') + '/' + replacement).strip('/').lower()
        if find('materials/' + candidate + '.vmt') is not None:
            return candidate
    return path


def select_meshes(model, bodygroups=None):
    """The meshes SetBodygroup shows. A group or value the model doesn't have is ignored, as in game."""
    native = model['native'].body_parts
    if not native:
        return [o for o in model['imported'] if o.type == 'MESH']
    groups = model['container'].bodygroups
    out = []
    # SourceIO files the meshes of body parts that share a name (two parts both called "studio",
    # the Rudhira bow's) under that one name, in order: each part's start in that list.
    start_of = {}
    for index, part in enumerate(native):
        variants = part.models
        base = start_of.get(part.name, 0)
        start_of[part.name] = base + sum(m.vertex_count > 0 for m in variants)
        choice = 0
        try:
            wanted = int((bodygroups or {}).get(str(index), 0))
            if 0 <= wanted < len(variants):
                choice = wanted
        except (TypeError, ValueError):
            pass
        if variants[choice].vertex_count == 0:
            continue
        imported = groups.get(part.name, [])
        visible = base + sum(m.vertex_count > 0 for m in variants[:choice])
        if visible >= len(imported):
            raise ValueError('Imported bodygroup model missing: ' + part.name)
        out.append(imported[visible])
    return out


def rotation(angles):
    # SCK: RotateAroundAxis Up(yaw), Right(pitch), Forward(roll).
    pitch, yaw, roll = map(math.radians, angles)
    return Matrix.Rotation(yaw, 4, 'Z') @ Matrix.Rotation(-pitch, 4, 'Y') @ Matrix.Rotation(roll, 4, 'X')


BRUSH_SHADERS = ('lightmapped', 'worldvertextransition', 'worldtwotextureblend', 'water', 'sdk_lightmapped',
                 'sdk_worldvertextransition')
UNLIT_SHADERS = ('unlitgeneric', 'unlittwotexture', 'sprite', 'spritecard', 'refract', 'wireframe', 'eyerefract')


def proxies(clean):
    """The material's "Proxies" block (scrolling, animated textures), copied as is."""
    m = re.search(r'"?proxies"?\s*\{', clean, re.I)
    if not m:
        return ''
    depth, i = 0, m.end() - 1
    while i < len(clean):
        depth += {'{': 1, '}': -1}.get(clean[i], 0)
        i += 1
        if depth == 0:
            break
    return '\t' + clean[m.start():i] + '\n'


def runtime_material_vmt(path):
    """A VMT rebuilt from a material that only exists at runtime (CreateMaterial in Lua), as the
    game read recorded it: the shader and the parameters the code passed, proxies included."""
    entry = B.runtime_materials.get(path) or B.runtime_materials.get('!' + path) or B.runtime_materials.get(path + '.vmt')
    if not entry:
        return None

    def block(params, indent):
        out = ''
        for key, value in sorted(params.items(), key=lambda kv: isinstance(kv[1], dict)):
            if isinstance(value, dict):
                out += '%s"%s"\n%s{\n%s%s}\n' % (indent, key, indent, block(value, indent + '\t'), indent)
            else:
                out += '%s"%s" "%s"\n' % (indent, key, value)
        return out
    return '"%s"\n{\n%s}\n' % (entry['shader'], block(entry['params'], '\t'))


def material_name(identifier, path, tint, fullbright=False):
    """The material the baked model points at. SCK only changes a part's look through its material
    override and its colour, so the baked model uses the very same material (same shader, same
    parameters) and only adds the colour. fullbright: the part has surpresslightning."""
    path = path.lower().replace('\\', '/').removeprefix('materials/').removesuffix('.vmt').lstrip('!')
    tint = list(tint or [255, 255, 255, 255])
    # A see-through colour isn't in the material: SCK's render.SetBlend isn't the same as $alpha with
    # $translucent (measured, most of all on top of another part), so the runtime draws such parts in
    # a pass of their own with render.SetBlend, as SCK does.
    tint[3] = 255
    white = tint[:3] == [255, 255, 255]
    buffer = find('materials/' + path + '.vmt')
    if buffer is not None:
        text = buffer.read().decode('utf-8', 'replace')
    else:
        text = runtime_material_vmt(path)
        if text is None:
            B.issues.append({'kind': 'missingMaterial', 'weapon': identifier, 'path': path})
            return path
    clean = re.sub(r'//[^\n]*', '', text)
    shader = re.match(r'\s*"?([\w]+)"?', clean).group(1)
    brush = shader.lower().startswith(BRUSH_SHADERS)
    if fullbright and shader.lower().startswith(UNLIT_SHADERS):
        fullbright = False  # already drawn without lighting
    if white and buffer is not None and not brush and not fullbright:
        return path
    name = 'models/%s/%s/%s' % (B.folder, identifier.lower(), re.sub(r'[^a-z0-9]+', '_', path)) + \
        ('' if white else '_' + '_'.join(str(int(v)) for v in tint)) + ('_fullbright' if fullbright else '')
    if name in B.vmts:
        return name

    def basics(keys):
        out = []
        for key in keys:
            m = re.search(r'(?im)^\s*"?' + re.escape(key) + r'"?\s+"?([^"\n]+?)"?\s*$', clean)
            if m:
                out.append('\t"%s" "%s"\n' % (key, m.group(1).strip()))
        return ''.join(out)

    # SCK's colour is render.SetColorModulation, which multiplies on top of the material's own
    # $color2 (measured: modulation acts as $color2 on model shaders); the bake writes the product.
    own = own_color2(re.sub(r'//[^\n]*', '', material_text(path)))
    color2 = tuple(round(own[i] * tint[i] / 255, 6) for i in range(3))

    if fullbright:
        # Engine lighting off: the texture at full brightness, unlit (animations kept).
        lines = ['"UnlitGeneric"\n{\n' + basics(('$basetexture', '$basetexturetransform', '$frame', '$surfaceprop', '$translucent',
                                                   '$alphatest', '$additive', '$nocull', '$vertexalpha', '$vertexcolor')) + proxies(clean)]
    elif brush:
        # A map material on a prop: the engine samples a stray lightmap texel instead of the
        # texture, so SCK's look changes from map to map. Bake the same texture as
        # VertexLitGeneric, like ZS's own sck_* materials (cl_materials.lua).
        lines = ['"VertexLitGeneric"\n{\n' + basics(('$basetexture', '$basetexturetransform', '$surfaceprop', '$translucent',
                                                       '$alphatest', '$nocull')) + proxies(clean)]
    elif buffer is not None and shader.lower() != 'patch' and proxy_writes_color2(clean):
        # A proxy sets $color2 every frame (GMod's PlayerColor on zombie and player sheets), which
        # would wipe a tint written there; SCK's modulation multiplies on top of what it sets. So
        # the proxies write a scratch value and one more multiplies the tint in last.
        B.vmts[name] = tint_after_proxies(clean, own_color2(clean), [v / 255 for v in tint[:3]])
        return name
    elif buffer is not None:
        # The original file with only the colour changed: a patch keeps everything else as is.
        values = '\t\t"$color2" "[%g %g %g]"\n' % color2
        B.vmts[name] =('"patch"\n{\n\t"include" "materials/%s.vmt"\n\t"insert"\n\t{\n%s\t}\n\t"replace"\n\t{\n%s\t}\n}\n'
                        % (path, values, values))
        return name
    else:
        body = clean[clean.index('{') + 1:].rsplit('}', 1)[0]
        lines = ['"' + shader + '"\n{\n' + body]
    # A copy (unlit or map material) has none of the original's keys but the basic ones, so its own
    # $color2 goes in even untinted.
    if not white or ((fullbright or brush) and color2 != (1.0, 1.0, 1.0)):
        # Measured in game: SCK's render.SetColorModulation equals $color2 on model shaders, lit and
        # unlit alike; $color does nothing on a model.
        lines[0] = re.sub(r'(?im)^\s*"?\$color2"?\s+[^\n]*\n', '', lines[0])
        lines.append('\t"$color2" "[%g %g %g]"\n' % color2)
    lines.append('}\n')
    text = ''.join(lines)
    if proxy_writes_color2(text) and color2 != (1.0, 1.0, 1.0):
        text = tint_after_proxies(text, own, [v / 255 for v in tint[:3]])
    B.vmts[name] = text
    return name


def proxies_span(text):
    """Where a material's Proxies block is: (start of its '{', end after its '}'), or None."""
    m = re.search(r'(?i)"?proxies"?\s*\{', text)
    if not m:
        return None
    depth, start = 0, m.end() - 1
    for i in range(start, len(text)):
        if text[i] == '{':
            depth += 1
        elif text[i] == '}':
            depth -= 1
            if depth == 0:
                return start, i + 1
    return None


def proxy_writes_color2(text):
    span = proxies_span(text)
    return bool(span and re.search(r'(?i)"?resultvar"?\s+"?\$color2\b', text[span[0]:span[1]]))


def tint_after_proxies(text, own, tint):
    """The material with its proxies writing $sck_color2 (starting at its own $color2) and a last
    Multiply proxy putting $sck_color2 x the tint in $color2."""
    start, end = proxies_span(text)
    block = re.sub(r'(?i)\$color2\b', '$sck_color2', text[start:end])
    block = block[:-1] + '\t"Multiply"\n\t{\n\t\t"srcVar1" "$sck_color2"\n\t\t"srcVar2" "$sck_tint"\n\t\t"resultVar" "$color2"\n\t}\n}'
    text = text[:start] + block + text[end:]
    head = text.index('{') + 1
    return (text[:head] + '\n\t"$sck_color2" "[%g %g %g]"\n\t"$sck_tint" "[%g %g %g]"\n' % (*own, *tint) + text[head:]).strip() + '\n'


def own_color2(text):
    """A material's own $color2 ("[r g b]" 0-1 or "{r g b}" 0-255), white if it has none."""
    m = re.search(r'(?im)^\s*"?\$color2"?\s+"?\s*([\[{])([^\]}]*)[\]}]', text)
    if not m:
        return (1.0, 1.0, 1.0)
    try:
        values = [float(x) for x in m.group(2).split()][:3]
    except ValueError:
        return (1.0, 1.0, 1.0)
    if m.group(1) == '{':
        values = [v / 255 for v in values]
    return tuple(values + [1.0] * (3 - len(values)))


def material_text(name, depth=0):
    """A material's text; a patch includes its original's (so translucency etc. still show)."""
    if name in B.vmts:
        text = B.vmts[name]
    else:
        buffer = find('materials/' + name + '.vmt')
        text = buffer.read().decode('utf-8', 'replace') if buffer else (runtime_material_vmt(name) or '')
    m = re.match(r'\s*"?patch"?\s*\{.*?"?include"?\s+"([^"]+)"', text, re.I | re.S)
    if m and depth < 4:
        included = m.group(1).lower().replace('\\', '/').removeprefix('materials/').removesuffix('.vmt')
        text = material_text(included, depth + 1) + '\n' + text
    return text


def material_exists(path):
    """Does the game have this material? Its own answer from the game read when there is one."""
    key = path.lower().replace('\\', '/')
    if key in B.in_game['materials']:
        return B.in_game['materials'][key]
    name = key.removeprefix('materials/').removesuffix('.vmt').lstrip('!')
    return find('materials/' + name + '.vmt') is not None or runtime_material_vmt(name) is not None


def override_of(piece):
    """A part's material override, if the game has that material. When it doesn't, the game
    ignores the override and the prop keeps its own materials (measured in game)."""
    material = piece.get('material') or None
    if material and not material_exists(material):
        B.issues.append({'kind': 'missingOverrideIgnored', 'path': material})
        return None
    return material


def is_map_material(path):
    """A material made for map surfaces (lightmapped), which a model can't draw as SCK shows it."""
    name = path.lower().replace('\\', '/').removeprefix('materials/').removesuffix('.vmt').lstrip('!')
    m = re.match(r'\s*"?(\w+)', re.sub(r'//[^\n]*', '', material_text(name)))
    return bool(m and m.group(1).lower().startswith(BRUSH_SHADERS))


def see_through(name):
    """Materials that let you see what's behind them (glass, alpha cut-outs, faded tints)."""
    text = material_text(name)
    return bool(re.search(r'"?\$(translucent|alphatest|additive|vertexalpha)"?\s+"?1', text, re.I) or
                re.search(r'"?\$alpha"?\s+"?0?\.\d', text, re.I) or
                re.match(r'\s*"?(unlitgeneric|refract|sprite)', re.sub(r'//[^\n]*', '', text), re.I) and 'debugwhite' not in name or
                see_through_shader(text))


def see_through_shader(text):
    """Shaders that draw see-through whatever their keys say (TranslucentLightmap, Wireframe)."""
    m = re.match(r'\s*"?(\w+)', re.sub(r'//[^\n]*', '', text))
    return bool(m and re.search(r'translucent|wireframe', m.group(1), re.I))


def blended(name):
    """Materials drawn blended (no depth write), whose look depends on what is drawn after them.
    $vertexalpha counts too: the engine blends it even where the alpha is 1 (measured: an opaque
    part SCK draws after it, inside it, paints over it)."""
    text = re.sub(r'//[^\n]*', '', material_text(name))
    return bool(re.search(r'"?\$(translucent|additive|vertexalpha)"?\s+"?1', text, re.I) or
                re.search(r'"?\$alpha"?\s+"?0?\.\d', text, re.I)) or reads_screen(name) or see_through_shader(text)


def lit_per_vertex(name):
    """Is a material lit per vertex on a model (VertexLitGeneric without bump map or phong, and the
    lightmapped/world shaders on a prop)? Its shading then follows the mesh's vertices, so merging
    or simplifying faces changes how it's lit (measured on a rifle: 0.05 -> 0.75%). Per-pixel lit
    (bump, phong) and unlit materials don't care how many vertices there are."""
    text = re.sub(r'//[^\n]*', '', material_text(name.lower().replace('\\', '/').removeprefix('materials/')
                                                  .removesuffix('.vmt').lstrip('!')))
    m = re.match(r'\s*"?(\w+)', text)
    shader = (m.group(1) if m else '').lower()
    if shader in ('unlitgeneric', 'unlittwotexture', 'sprite', 'refract', 'water', 'wireframe', 'modulate'):
        return False
    return not re.search(r'"?\$(bumpmap|normalmap|phong)"?\s+"?[^"\s0]', text, re.I)


UNLIT_COPY_BREAKS = ('$bumpmap', '$normalmap', '$phong', '$selfillum', '$emissiveblendenabled', '$detail', '$envmap',
                     '$rimlight', '$lightwarptexture', '$fleshinteriorenabled')


def unlit_copy_exact(name):
    """Does an UnlitGeneric copy draw this material the way SCK's fullbright part (the same material
    with the engine's lighting off) looks? Not when the material uses anything UnlitGeneric lacks or
    lights itself (bump, phong, self-illumination, emissive glow, detail, envmap...)."""
    text = re.sub(r'//[^\n]*', '', material_text(name.lower().replace('\\', '/').removeprefix('materials/')
                                                  .removesuffix('.vmt').lstrip('!')))
    m = re.match(r'\s*"?(\w+)', text)
    if m and m.group(1).lower() in UNLIT_SHADERS:
        return True
    # The copy is UnlitGeneric with VertexLitGeneric's texture keys: any other shader (Refract,
    # TranslucentLightmap...) draws its own way, so it keeps its material in an unlit draw.
    if not m or m.group(1).lower() != 'vertexlitgeneric':
        return False
    for key in UNLIT_COPY_BREAKS:
        for value in re.findall(r'(?im)^\s*"?%s"?\s+"?([^"\n]*)' % re.escape(key), text):
            if value.strip() not in ('', '0', '[0 0 0]', '[ 0 0 0 ]'):
                return False
    return True


def reads_screen(name):
    """Materials that draw what's already on screen behind them (Refract, Water). The engine copies
    the screen once before a model draws, so whatever SCK drew before such a part has to be in an
    earlier draw of the baked model to show through it."""
    m = re.match(r'\s*"?(\w+)', re.sub(r'//[^\n]*', '', material_text(name)))
    return bool(m and m.group(1).lower() in ('refract', 'water'))


def drawn_pose(component, path, flex=False, pose=None):
    """Per bone: the move from the file's bind pose to how SCK draws the prop (measured in game,
    on the same kind of entity SCK makes: a client prop, or a ClientsideModel for flexmdl parts).
    pose: a recorded prop's own bones (the sequence its entity's code put it in), instead."""
    rest = native_bind(component['native'])
    runtime = pose or (B.poses.get(path.lower() + '|flex') if flex else None) or B.poses.get(path.lower())
    deltas = {}
    for name, bind in rest.items():
        row = runtime.get(name) if runtime else None
        if row is None:
            deltas[name] = Matrix.Identity(4)
            continue
        drawn = Matrix((row[0:4], row[4:8], row[8:12], (0, 0, 0, 1)))
        deltas[name] = drawn @ bind.inverted()
    if runtime is None:
        B.issues.append({'kind': 'noDrawnPose', 'model': path})
    return deltas, component['native'].bones[0].name


def mesh_rows(obj, full, material_of, bone_index, draw_order, deltas, root_bone, inversed, part='', tolerance=0.0, skin=None):
    """Triangles as (material, [(bone, position, normal, uv[, links]) x3], SCK draw index, (part, source material)).
    skin: {prop bone name: model bone} for a bonemerged part. Its mesh stays in the file's bind pose
    and every vertex keeps its bone weights ('links'): the model's bones follow the skeleton the
    part is merged onto, as the engine's bonemerge does."""
    mesh = obj.data.copy()
    names = {g.index: g.name for g in obj.vertex_groups}
    links = {}
    if skin is not None:
        for v in mesh.vertices:
            groups = [(skin[names[g.group]], g.weight) for g in v.groups if g.weight > 0 and names.get(g.group) in skin]
            total = sum(w for _, w in groups)
            links[v.index] = [(b, w / total) for b, w in sorted(groups, key=lambda g: -g[1])] if total > 0 else \
                [(skin[root_bone], 1.0)]
    moved = {}
    if skin is None:
        # The file's bind-pose mesh, moved bone by bone to where the game draws it.
        for v in mesh.vertices:
            groups = [(names.get(g.group), g.weight) for g in v.groups if g.weight > 0 and names.get(g.group) in deltas]
            if groups:
                total = sum(w for _, w in groups)
                m = sum((deltas[n] * (w / total) for n, w in groups[1:]), deltas[groups[0][0]] * (groups[0][1] / total))
            else:
                m = deltas[root_bone]
            moved[v.index] = m.to_3x3()
            v.co = m @ v.co
    mesh.update()
    # The original shading normals by position, kept through the merge and simplification below.
    original = {}
    for loop in mesh.loops:
        key = tuple(round(v, 4) for v in mesh.vertices[loop.vertex_index].co)
        original.setdefault(key, []).append(mesh.corner_normals[loop.index].vector.copy())
    B.stats['sourceTriangles'] += sum(len(poly.vertices) - 2 for poly in mesh.polygons)
    # Fewer or moved vertices only where the shading doesn't follow them (lit_per_vertex).
    drawn_with = [material_of(str(m.get('full_path', m.name))) for m in mesh.materials if m is not None]
    reshape = skin is None and not any(lit_per_vertex(m) for m in drawn_with)
    if not reshape:
        tolerance = 0.0
    # The file's own tangents at every corner, for a mesh the simplification below changes (as the
    # normals above): each new corner takes the nearest original corner's, on the same side of a uv
    # seam and facing the same way. Without them studiomdl works out new ones, which under SCK's
    # uneven scales shade bump-mapped parts differently (measured).
    carried = None
    file_tangents = (B.models.get(obj.get('sck_model', '')) or {}).get('tangents')
    file_uv = obj.data.uv_layers.active
    if file_tangents and file_uv and tolerance > 0:
        from mathutils import kdtree
        entries = []
        for loop in obj.data.loops:
            vi = loop.vertex_index
            s = file_uv.data[loop.index].uv
            found = near_lookup(file_tangents, obj.data.vertices[vi].co, s.x, 1 - s.y)
            if not found:
                continue
            own = obj.data.corner_normals[loop.index].vector
            tangent = max(found, key=lambda c: c[0].dot(own))[1]
            turn = moved.get(vi)
            entries.append((mesh.vertices[vi].co.copy(), turn @ own if turn is not None else own.copy(), (s.x, s.y),
                            turn @ Vector(tangent[:3]) if turn is not None else Vector(tangent[:3]), tangent[3]))
        if entries:
            tree = kdtree.KDTree(len(entries))
            for i, e in enumerate(entries):
                tree.insert(e[0], i)
            tree.balance()
            carried = (tree, entries)
    reference = None
    simpler = simplified(mesh, full, tolerance)
    if simpler is not None:
        reference = mesh
        reference.calc_loop_triangles()
        ref_tree = BVHTree.FromPolygons([v.co for v in reference.vertices], [tuple(t.vertices) for t in reference.loop_triangles])
        ref_size = max((max(v.co[i] for v in reference.vertices) - min(v.co[i] for v in reference.vertices)) for i in range(3))
        B.stats['simplified'] = B.stats.get('simplified', 0) + sum(len(p.vertices) - 2 for p in reference.polygons) - \
            sum(len(p.vertices) - 2 for p in simpler.polygons)
        mesh = simpler

        def transfer(point, face_normal):
            # The original shading at this point: the corner normals of the original triangle under
            # it, interpolated; across a hard edge, the side facing the same way.
            nearest = ref_tree.find_nearest(point)
            if nearest[0] is None:
                return None
            hits = ref_tree.find_nearest_range(point, nearest[3] + ref_size * 1e-4) or [nearest]
            hit = max(hits, key=lambda h: h[1].dot(face_normal))
            tri = reference.loop_triangles[hit[2]]
            a_, b_, c_ = (reference.vertices[i].co for i in tri.vertices)
            w = geometry.barycentric_transform(point, a_, b_, c_, Vector((1, 0, 0)), Vector((0, 1, 0)), Vector((0, 0, 1)))
            n = sum((reference.corner_normals[l].vector * max(0.0, wi) for l, wi in zip(tri.loops, w)), Vector((0, 0, 0)))
            return n.normalized() if n.length > 1e-9 else hit[1]

    def drawn_normal(local, face_normal, fallback):
        # At a hard edge a position has one original normal per side: take the one of this
        # triangle's side (closest to its own facing); Blender's recomputed normal after the
        # simplification is a smooth average and would pick a side at random.
        choices = original.get(tuple(round(v, 4) for v in local))
        if choices:
            return max(choices, key=lambda c: c.dot(face_normal))
        if reference is not None:
            return transfer(local, face_normal) or fallback
        return fallback
    mesh.calc_loop_triangles()
    # SCK scales a part with a render matrix, and the engine turns lighting normals by that same
    # matrix (no inverse-transpose), then normalizes: the bake does the same.
    normal_matrix = full.to_3x3()
    uv = mesh.uv_layers.active
    # The file's own tangents, turned the same way (the vertex shader normalizes normal and tangent and
    # builds the bitangent from them): written into the compiled model (patch_tangents). Taken from
    # the file's vertices as they are; after a simplification, carried over (see above).
    same_mesh = reference is None
    tangents = (B.models.get(obj.get('sck_model', '')) or {}).get('tangents') if same_mesh else None
    source_uv = obj.data.uv_layers.active
    out = []
    for tri in mesh.loop_triangles:
        native = mesh.materials[tri.material_index] if tri.material_index < len(mesh.materials) else None
        native_path = str(native.get('full_path', native.name)) if native else 'models/debug/debugwhite'
        mat = material_of(native_path)
        loops = list(tri.loops)
        # SCK draws a view part with negative X size with front faces culled instead of back faces;
        # every other mirrored part shows its insides, and so does the bake.
        if inversed:
            loops.reverse()
        verts = []
        for li in loops:
            loop = mesh.loops[li]
            local = mesh.vertices[loop.vertex_index].co
            co = full @ local
            n = mesh.corner_normals[li].vector
            if same_mesh:
                # The mesh is the file's own (no merge or simplification): this corner's own normal
                # from the file, turned with its vertex to where the game draws it. (Picking by facing
                # among the normals at a position can take a neighbour's where hard and smooth edges
                # meet.)
                vi = loop.vertex_index
                own = obj.data.corner_normals[li].vector
                n = moved[vi] @ own if vi in moved else own.copy()
            else:
                n = drawn_normal(local, tri.normal, n)
            n = (normal_matrix @ n).normalized()
            t = uv.data[li].uv if uv else Vector((0, 0))
            if tangents and source_uv:
                vi = loop.vertex_index
                s = source_uv.data[li].uv
                found = near_lookup(tangents, obj.data.vertices[vi].co, s.x, 1 - s.y)
                if found:
                    own = obj.data.corner_normals[li].vector
                    tangent = max(found, key=lambda c: c[0].dot(own))[1]
                    turned = normal_matrix @ (moved[vi] @ Vector(tangent[:3]) if vi in moved else Vector(tangent[:3]))
                    if turned.length > 1e-9:
                        turned.normalize()
                        B.tangents[smd_key(co, n, (t.x, t.y))] = (turned.x, turned.y, turned.z, tangent[3])
            elif carried is not None:
                tree, entries = carried
                near = tree.find_n(local, 8)
                if near:
                    closest = near[0][2]
                    pool = [entries[i] for _, i, d in near if d <= closest + 1e-4]
                    best = min(pool, key=lambda e: ((e[2][0] - t.x) ** 2 + (e[2][1] - t.y) ** 2, -e[1].dot(tri.normal)))
                    turned = normal_matrix @ best[3]
                    if turned.length > 1e-9:
                        turned.normalize()
                        B.tangents[smd_key(co, n, (t.x, t.y))] = (turned.x, turned.y, turned.z, best[4])
            if skin is not None:
                weights = links[loop.vertex_index]
                verts.append((weights[0][0], co, n, (t.x, t.y), weights))
            else:
                verts.append((bone_index, co, n, (t.x, t.y)))
        out.append((mat, verts, draw_order, (part, native_path)))
    bpy.data.meshes.remove(mesh)
    if reference is not None:
        bpy.data.meshes.remove(reference)
    return out


def merge_flat_rows(rows):
    """Flat triangles merged into fewer, after the hidden faces are gone (a big merged face partly
    hidden couldn't be dropped). Two triangles merge only where they lie flat together and one flat
    map from position to uv and shading normal fits both: cut up again differently, other faces would
    bend the texture or move the highlights, where these draw the same. The new triangles reuse the
    original corners as they are (position, normal, uv, so their tangents too). Per-vertex lit
    materials stay as they are (lit_per_vertex), as do bonemerged parts."""
    out, groups, plain = [], {}, {}
    for t in rows:
        verts = t[1]
        if t[0] not in plain:
            plain[t[0]] = not lit_per_vertex(t[0])
        if len(verts) != 3 or any(len(v) > 4 for v in verts) or len({v[0] for v in verts}) != 1 or not plain[t[0]]:
            out.append([t])
            continue
        key = (t[0], repr(t[2]), t[3], verts[0][0])
        if key not in groups:
            groups[key] = []
            out.append(groups[key])
        groups[key].append(t)
    result = []
    for tris in out:
        result += merged_flat(tris) if len(tris) > 1 else tris
    return result


def merged_flat(tris):
    bm = bmesh.new()
    slot = bm.loops.layers.int.new('corner')
    corners, origin, verts, index, kept = [], [], [], {}, []
    for order, t in enumerate(tris):
        face_verts = []
        for v in t[1]:
            k = tuple(round(c, 5) for c in v[1])
            if k not in index:
                index[k] = len(verts)
                verts.append(bm.verts.new(v[1]))
            face_verts.append(verts[index[k]])
        if len(set(face_verts)) < 3:
            kept.append((order, t))
            continue
        try:
            face = bm.faces.new(face_verts)
        except ValueError:
            kept.append((order, t))
            continue
        for loop in face.loops:
            loop[slot] = len(corners)
            corners.append(t[1][face_verts.index(loop.vert)])
            origin.append(order)
    bm.normal_update()
    size = max((max(v.co[i] for v in verts) - min(v.co[i] for v in verts)) for i in range(3)) if verts else 0

    def data(loop):
        c = corners[loop[slot]]
        return Vector(c[1]), Vector(c[3]), Vector(c[2])

    def fits(a, b):
        if a.normal.dot(b.normal) < 0.99999:
            return False
        ca = [data(l) for l in a.loops]
        for loop in b.loops:
            co, uv, n = data(loop)
            mine = next((data(l) for l in a.loops if l.vert is loop.vert), None)
            if mine is not None:
                if (mine[1] - uv).length > 1e-6 or (mine[2] - n).length > 1e-5:
                    return False
                continue
            if abs((co - ca[0][0]).dot(a.normal)) > size * 1e-5:
                return False
            w = geometry.barycentric_transform(co, ca[0][0], ca[1][0], ca[2][0], Vector((1, 0, 0)), Vector((0, 1, 0)), Vector((0, 0, 1)))
            if w is None:
                return False
            guess_uv = ca[0][1] * w[0] + ca[1][1] * w[1] + ca[2][1] * w[2]
            guess_n = ca[0][2] * w[0] + ca[1][2] * w[1] + ca[2][2] * w[2]
            if (guess_uv - uv).length > 1e-4 or (guess_n - n).length > 1e-3:
                return False
        return True
    for edge in bm.edges:
        pair = edge.link_faces
        edge.smooth = len(pair) == 2 and fits(pair[0], pair[1])
    before = len(bm.faces)
    bmesh.ops.dissolve_limit(bm, angle_limit=math.radians(.05), use_dissolve_boundaries=False,
                             verts=list(bm.verts), edges=list(bm.edges), delimit={'SHARP'})
    bmesh.ops.triangulate(bm, faces=list(bm.faces))
    t0 = tris[0]
    for face in bm.faces:
        kept.append((min(origin[l[slot]] for l in face.loops), (t0[0], [corners[l[slot]] for l in face.loops], t0[2], t0[3])))
    B.stats['flatMerged'] = B.stats.get('flatMerged', 0) + before - len(bm.faces)
    bm.free()
    # In the original order: neighbouring triangles stay together, which the download's compression needs.
    kept.sort(key=lambda k: k[0])
    return [t for _, t in kept]


def simplified(mesh, full, tolerance):
    """A simpler copy of the mesh whose surface stays within `tolerance` of the original, measured in
    the gun's space, or None. Blender's collapse decimation keeps UV seams and material borders; the
    check runs both ways (every simplified vertex near the original surface and the other way round)."""
    tris = sum(len(p.vertices) - 2 for p in mesh.polygons)
    if tolerance <= 0 or tris < 150:
        return None
    points = [full @ v.co for v in mesh.vertices]
    original_tree = BVHTree.FromPolygons(points, [tuple(p.vertices) for p in mesh.polygons])
    holder = bpy.data.objects.new('sck_simplify', mesh)
    bpy.context.scene.collection.objects.link(holder)
    modifier = holder.modifiers.new('decimate', 'DECIMATE')
    modifier.use_collapse_triangulate = True
    best = None
    try:
        for ratio in (0.5, 0.3, 0.18, 0.1, 0.05):
            modifier.ratio = ratio
            deps = bpy.context.evaluated_depsgraph_get()
            trial = bpy.data.meshes.new_from_object(holder.evaluated_get(deps), depsgraph=deps)
            ok = len(trial.polygons) > 0
            if ok:
                trial_points = [full @ v.co for v in trial.vertices]
                trial_tree = BVHTree.FromPolygons(trial_points, [tuple(p.vertices) for p in trial.polygons])
                for tree, pts in ((original_tree, trial_points), (trial_tree, points)):
                    for pt in pts:
                        hit = tree.find_nearest(pt)
                        if hit[0] is None or hit[3] > tolerance:
                            ok = False
                            break
                    if not ok:
                        break
            if not ok:
                bpy.data.meshes.remove(trial)
                break
            if best is not None:
                bpy.data.meshes.remove(best)
            best = trial
    finally:
        bpy.data.objects.remove(holder)
    return best


def clip_rows(rows, planes):
    """Cuts triangles at SCK clip planes (render.PushCustomClipPlane keeps the side the normal points
    to). Edges crossing a plane are split; position, normal and UV are interpolated."""
    for normal, distance in planes:
        out = []
        for mat, verts, order, src in rows:
            sides = [normal.dot(v[1]) - distance for v in verts]
            if all(s >= 0 for s in sides):
                out.append((mat, verts, order, src))
                continue
            if all(s < 0 for s in sides):
                continue
            poly = []
            for i in range(3):
                a_, b_ = verts[i], verts[(i + 1) % 3]
                sa, sb = sides[i], sides[(i + 1) % 3]
                if sa >= 0:
                    poly.append(a_)
                if (sa >= 0) != (sb >= 0):
                    t = sa / (sa - sb)
                    poly.append((a_[0], a_[1].lerp(b_[1], t), a_[2].lerp(b_[2], t).normalized(),
                                 (a_[3][0] + (b_[3][0] - a_[3][0]) * t, a_[3][1] + (b_[3][1] - a_[3][1]) * t)))
            for i in range(1, len(poly) - 1):
                out.append((mat, [poly[0], poly[i], poly[i + 1]], order, src))
        rows = out
    return rows


INSIDE_RAYS = None


def closed_mesh(tris):
    """Is every edge of these triangles shared by an even number of them (positions to 1/1000)?"""
    edges = {}
    for t in tris:
        keys = [tuple(round(x, 3) for x in v[1]) for v in t[1]]
        for a, b in ((0, 1), (1, 2), (2, 0)):
            edge = (keys[a], keys[b]) if keys[a] < keys[b] else (keys[b], keys[a])
            edges[edge] = edges.get(edge, 0) + 1
    return all(n % 2 == 0 for n in edges.values())


def cull_hidden(targets, blockers):
    """Drops target triangles nothing can ever see: those lying inside another part's solid (the
    ends of parts sunk into other parts, faces pressed against another part). A triangle goes only
    when every point checked on it (centre, corners, edge middles), nudged just off its front, is
    inside the same other part's closed shell (an odd number of crossings along three rays); a
    face seen through any gap stays. Only parts on the same bone count (parts on other bones move
    apart in animations); see-through materials never hide anything. Also drops a face exactly
    covered by a part SCK draws later on the same surface."""
    global INSIDE_RAYS
    if INSIDE_RAYS is None:
        INSIDE_RAYS = [Vector(d).normalized() for d in ((0.577, 0.577, 0.577), (-0.62, 0.47, -0.63), (0.31, -0.89, 0.33))]
    # See-through: by material, or by a colour SCK draws with render.SetBlend (B.blend_parts; the
    # baked material leaves that alpha out).
    see_mats = {m for m in {t[0] for t in blockers} if see_through(m)}
    see = lambda t: t[0] in see_mats or t[3][0] in B.blend_parts
    index_of = {id(t): i for i, t in enumerate(blockers)}
    triangles = blockers
    target_ids = {id(t) for t in targets}
    hidden = set()

    by_bone = {}
    for i, t in enumerate(blockers):
        by_bone.setdefault(t[1][0][0], []).append(i)
    for bone, members in by_bone.items():
        # Every triangle on the bone (for the same-surface rule), and one solid per part.
        every_points, every_polys, every_owner = [], [], []
        part_tris = {}
        for i in members:
            base = len(every_points)
            every_points += [v[1] for v in triangles[i][1]]
            every_polys.append((base, base + 1, base + 2))
            every_owner.append(i)
            part_tris.setdefault(triangles[i][3][0], []).append(i)
        # Only a part opaque all over is a solid: with a see-through pane (a glass tube's) its
        # opaque faces aren't a closed shell, and what is inside shows through the pane.
        part_tris = {part: tris for part, tris in part_tris.items() if not any(see(triangles[i]) for i in tris)}
        # And only a closed one (every edge shared by an even number of faces): the inside test
        # counts crossings, which an open mesh (a locker with its door open) gets wrong.
        part_tris = {part: tris for part, tris in part_tris.items() if closed_mesh([triangles[i] for i in tris])}
        every_tree = BVHTree.FromPolygons(every_points, every_polys, epsilon=0.0)
        solids = {}
        for part, tris in part_tris.items():
            pts = [v[1] for i in tris for v in triangles[i][1]]
            lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
            hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
            solids[part] = (BVHTree.FromPolygons(pts, [(k, k + 1, k + 2) for k in range(0, len(pts), 3)], epsilon=0.0), lo, hi)

        def inside(solid, q):
            tree, lo, hi = solid
            if not (lo.x <= q.x <= hi.x and lo.y <= q.y <= hi.y and lo.z <= q.z <= hi.z):
                return False
            for d in INSIDE_RAYS:
                crossings, origin = 0, q
                for _ in range(64):
                    loc, nrm, index, dist = tree.ray_cast(origin, d, 1e5)
                    if loc is None:
                        break
                    crossings += 1
                    origin = loc + d * 1e-4
                if crossings % 2 == 0:
                    return False
            return True

        for i in members:
            if id(triangles[i]) not in target_ids:
                continue
            verts, order, own = triangles[i][1], triangles[i][2], triangles[i][3][0]
            a_, b_, c_ = (v[1] for v in verts)
            normal = (b_ - a_).cross(c_ - a_)
            if normal.length < 1e-9:
                hidden.add(i)
                continue
            normal.normalize()
            centre = (a_ + b_ + c_) / 3
            # Check points spread over the whole triangle, at most about a quarter unit apart (a long
            # thin triangle can show through a slit between other parts), pulled in a hair from the
            # edges. The centre first: most triangles are visible and fail there.
            n = min(64, max(2, math.ceil(max((b_ - a_).length, (c_ - b_).length, (a_ - c_).length) / 0.25)))
            points = [centre] + [centre.lerp(a_ * (1 - (u + w) / n) + b_ * (u / n) + c_ * (w / n), .97)
                                 for u in range(n + 1) for w in range(n + 1 - u)]

            # Same surface as an opaque part SCK draws later: in game that part covers this face
            # (through a see-through one, like a glass or shield sheet, this face still shows). Only
            # truly the same surface: the depth buffer tells apart faces far closer than a hundredth
            # of a unit (the Box of Crayons' yellow front lies 0.006 before its green shell's).
            def covered_at(point):
                for loc, hit_normal, index, dist in every_tree.find_nearest_range(point, 0.001):
                    other = every_owner[index]
                    if other != i and triangles[other][2] > order and hit_normal.dot(normal) > 0.999 and \
                            not see(triangles[other]):
                        return True
                return False
            if all(covered_at(p) for p in points):
                hidden.add(i)
                continue
            # Inside another part's solid at every point.
            candidates = [s for part, s in solids.items() if part != own]
            enclosed = bool(candidates)
            for p in points:
                q = p + normal * 0.01
                if not any(inside(s, q) for s in candidates):
                    enclosed = False
                    break
            if enclosed:
                hidden.add(i)
    return [t for t in targets if index_of[id(t)] not in hidden]


def draw_layers(triangles, kind=None, level=None):
    """SCK draws part by part, so an opaque part drawn after a blended one (glow shell, glass) paints
    over it even where the blended part is in front. One model draw always does its opaque meshes
    before its blended ones, so the model is split into layers drawn one after another: a new layer
    starts at every opaque part SCK draws after a blended one. level: part -> how many exact twins
    SCK draws before it (see twin_level); a layer's opaque parts are drawn level by level, so the
    later twin covers the earlier one as in SCK. Returns each layer's triangles."""
    import bisect
    marks = sorted({t[2] for t in triangles if blended(t[0])})
    if not marks or not triangles:
        layers = [triangles] if triangles else []
    else:
        # Slot 2k: opaque parts after k blended ones; slot 2k+1: the k-th blended part. A part that
        # draws the screen behind it (a Refract window) goes whole into its blended slot: in SCK the
        # engine copies the screen once before that prop, so its window shows what was drawn before
        # it, not its own body (drawn first in the same draw).
        screen_orders = {t[2] for t in triangles if reads_screen(t[0])}
        slot_of = lambda m, o: 2 * bisect.bisect_left(marks, o) + (1 if blended(m) or o in screen_orders else 0)
        used = sorted({slot_of(t[0], t[2]) for t in triangles})
        starts = [s for s in used if s % 2 == 0 and any(u % 2 == 1 and u < s for u in used)]
        # A part that draws the screen behind it starts a draw of its own (see reads_screen).
        starts = sorted(set(starts) | {slot_of(t[0], t[2]) for t in triangles if reads_screen(t[0]) and slot_of(t[0], t[2]) > used[0]})
        layer_of = lambda s: bisect.bisect_right(starts, s)
        layers = [[] for _ in range(len(starts) + 1)]
        for t in triangles:
            layers[layer_of(slot_of(t[0], t[2]))].append(t)
        layers = [layer for layer in layers if layer]
    if level:
        split = []
        for layer in layers:
            solid = [t for t in layer if not blended(t[0])]
            top = max((level.get(t[3][0], 0) for t in solid), default=0)
            if top == 0:
                split.append(layer)
                continue
            for k in range(top + 1):
                sub = [t for t in solid if level.get(t[3][0], 0) == k]
                if k == top:
                    sub += [t for t in layer if blended(t[0])]
                if sub:
                    split.append(sub)
        layers = split
    if kind is None:
        return layers
    # Parts drawn another way (kind: 'unlit', engine lighting off) are their own draws, in SCK's order.
    out = []
    for layer in layers:
        kind_at = {t[2]: kind(t) for t in layer}
        runs = []
        for order in sorted(kind_at):
            if not runs or runs[-1][0] != kind_at[order]:
                runs.append((kind_at[order], set()))
            runs[-1][1].add(order)
        out += [[t for t in layer if t[2] in orders] for _, orders in runs]
    return out


def light_clusters(tris, modes, rules):
    """Parts clustered by where SCK lights them (see the light groups in bake_group). Returns
    ({(bone, part): cluster id}, {cluster id: (bone, light point in the bone's frame)}) for every
    cluster but each bone's main one (most area), which stays in the main draws. rules: the
    weapon's own light_groups / light_radius, if its section sets them."""
    radius = float(rules.get('light_radius', B.opt['light_radius']))
    most = int(rules.get('light_groups', B.opt['light_groups']))
    if most <= 1:
        return {}, {}
    area, eligible = {}, {}
    for t in tris:
        key = (t[1][0][0], t[3][0])
        lit = B.part_light.get(key) is not None and len(t[1][0]) <= 4 and not blended(t[0]) and not reads_screen(t[0])
        if lit:
            for k in ('v', 'w'):
                el = modes[k][0]['elements'].get(t[3][0])
                if el and el.get('surpresslightning'):
                    lit = False
        eligible[key] = eligible.get(key, True) and lit
        a_, b_, c_ = (v[1] for v in t[1])
        area[key] = area.get(key, 0.0) + (b_ - a_).cross(c_ - a_).length / 2
    by_bone = {}
    for (bone, name), ok in eligible.items():
        if ok and area[(bone, name)] > 0:
            by_bone.setdefault(bone, []).append(name)
    part_cluster, cluster_light = {}, {}
    for bone, names in by_bone.items():
        pts = {n: B.part_light[(bone, n)] for n in names}

        def mean(members):
            total = sum(area[(bone, n)] for n in members)
            return sum((pts[n] * area[(bone, n)] for n in members), Vector((0, 0, 0))) / total

        centres, assign = [mean(names)], {n: 0 for n in names}
        while len(centres) < most:
            far = max(names, key=lambda n: (pts[n] - centres[assign[n]]).length)
            if (pts[far] - centres[assign[far]]).length <= radius:
                break
            centres.append(pts[far].copy())
            for _ in range(6):
                assign = {n: min(range(len(centres)), key=lambda c: (pts[n] - centres[c]).length) for n in names}
                centres = [mean([n for n in names if assign[n] == c]) if any(assign[n] == c for n in names) else centres[c]
                           for c in range(len(centres))]
        used = {assign[n] for n in names}
        if len(used) < 2:
            continue
        main = max(used, key=lambda c: sum(area[(bone, n)] for n in names if assign[n] == c))
        ids = {}
        for c in sorted(used - {main}):
            ids[c] = len(cluster_light) + 1
            cluster_light[ids[c]] = (bone, centres[c])
        for n in names:
            if assign[n] in ids:
                part_cluster[(bone, n)] = ids[assign[n]]
    return part_cluster, cluster_light


def write_smd(path, bones, triangles, tangents=None):
    """Bones as (name, parent, local matrix); a vertex with 'links' gets those bone weights, else
    all of it on its one bone. tangents: a list that gets [position, normal, uv, tangent] of every
    vertex whose own tangent the bake knows (B.tangents), for patch_tangents."""
    if tangents is not None:
        seen = set()
        for t in triangles:
            for v in t[1]:
                key = smd_key(v[1], v[2], v[3])
                if key in B.tangents and key not in seen:
                    seen.add(key)
                    tangents.append([round(x, 5) for x in (*v[1], *v[2], *v[3], *B.tangents[key])])
    with open(path, 'w', encoding='ascii', newline='\n') as f:
        f.write('version 1\nnodes\n')
        for i, (name, parent, _) in enumerate(bones):
            f.write('%d "%s" %d\n' % (i, name, parent))
        f.write('end\nskeleton\ntime 0\n')
        for i, (_, _, local) in enumerate(bones):
            t = local.to_translation()
            r = local.to_3x3().normalized().to_euler('XYZ')
            f.write('%d %.6f %.6f %.6f %.6f %.6f %.6f\n' % (i, t.x, t.y, t.z, r.x, r.y, r.z))
        f.write('end\ntriangles\n')
        for t in triangles:
            mat, verts = t[0], t[1]
            f.write(mat + '\n')
            for v in verts:
                bone, co, n, uv = v[:4]
                links = v[4] if len(v) > 4 else [(bone, 1.0)]
                f.write('%d %.6f %.6f %.6f %.6f %.6f %.6f %.6f %.6f %d %s\n' % (
                    bone, co.x, co.y, co.z, n.x, n.y, n.z, uv[0], uv[1], len(links),
                    ' '.join('%d %.6f' % (b, w) for b, w in links)))
        f.write('end\n')


def vertex_bones(v):
    """Every bone a vertex hangs on."""
    return [b for b, _ in v[4]] if len(v) > 4 else [v[0]]


def weapon_code(weapon):
    """The weapon's own Lua, comments removed."""
    key = tuple(e['path'] if isinstance(e, dict) else e for e in weapon.get('sourceFiles') or [])
    if key not in B.code_cache:
        text = ''
        for entry in key:
            path = B.source / entry
            if path.exists():
                text += path.read_text(encoding='utf-8', errors='replace') + '\n'
        B.code_cache[key] = re.sub(r'--\[\[.*?\]\]|--[^\n]*', '', text, flags=re.S)
    return B.code_cache[key]


CODE_REASONS = ('its clientside model is used by code', 'shown/hidden by ammo count', 'a laser starts at it',
                'the swing trail follows it', 'bonemerged', 'cut by a clip plane the code moves',
                'its bones are set by code (bbp)', 'code runs while it draws (Prefunc/Postfunc)')


def strings_in(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        value = list(value.values())
    return [s for v in value for s in strings_in(v)] if isinstance(value, list) else []


def model_uses(code, table, elements):
    """What the weapon's code does with its parts' clientside models (element.modelEnt), function by
    function, also through local names (local hands = stbl.VElements["hands"]; local ent =
    hands.modelEnt). Returns (merged, used): parts whose model the code only bonemerges onto the
    viewmodel (ZS's zombie arms: ent:SetParent(vm) and ent:AddEffects(EF_BONEMERGE), the same as
    SCK's own bonemerge), and parts whose model it uses any other way."""
    merged, used = set(), set()
    if 'modelEnt' not in code:
        return merged, used
    chunks = re.split(r'(?m)^(?=(?:local\s+)?function\b)', code)
    for name in elements:
        if '"%s"' % name not in code and "'%s'" % name not in code:
            continue
        part = r'\b\w+\s*\.\s*%s\s*\[\s*["\']%s["\']\s*\]' % (table, re.escape(name))
        calls, other, seen = [], False, False
        for chunk in chunks:
            holders = [part] + [r'\b%s\b' % re.escape(v) for v in
                                re.findall(r'(\w+)\s*=\s*%s\s*$' % part, chunk, re.M)]
            model = r'(?:%s)\s*\.\s*modelEnt\b' % '|'.join(holders)
            if not re.search(model, chunk):
                continue
            seen = True
            ents = [model] + [r'\b%s\b' % re.escape(v) for v in re.findall(r'(\w+)\s*=\s*%s' % model, chunk)]
            ent = '(?:%s)' % '|'.join(ents)
            calls += re.findall(r'%s\s*:\s*(\w+)\s*\(([^)]*)\)' % ent, chunk)
            # Passed to anything but an IsValid check: some other use.
            other = other or any(not f.endswith('IsValid') for f in re.findall(r'(\w+)\s*\(\s*%s\s*[,)]' % ent, chunk))
        if not seen:
            continue
        methods = {m for m, _ in calls}
        idiom = {'SetParent', 'AddEffects'} <= methods <= {'SetParent', 'AddEffects', 'IsValid'} and not other and \
            all(arg.strip() == 'EF_BONEMERGE' for m, arg in calls if m == 'AddEffects') and \
            all(re.fullmatch(r'\s*(vm|\w+\s*:\s*GetViewModel\(\s*\))\s*', arg) for m, arg in calls if m == 'SetParent')
        (merged if idiom else used).add(name)
    return merged, used


def left_for_sck(elements, code, view, look=None):
    """Parts SCK keeps drawing, with the reason (what one model can't hold), and the parts weapon
    code moves, turns or resizes while playing (self.VElements[...] inside methods). Moving parts
    are baked on bones of their own, which follow the weapon's table every frame.
    Returns (keep: {name: reason}, moving: set of names)."""
    table = (look or {}).get('viewTable', 'VElements') if view else 'WElements'
    keep = {}
    for name, piece in elements.items():
        kind = piece.get('type')
        if kind in ('Sprite', 'Quad'):
            keep[name] = kind.lower()
        elif kind == 'ClipPlane':
            continue  # baked: the part it cuts is cut in the mesh
        elif kind != 'Model':
            keep[name] = 'type ' + str(kind)
        elif piece.get('size_angle'):
            # SCK sets angles on its scale matrix (cl_sck.lua), which replaces the scale: not measured.
            keep[name] = 'rotated scale (size_angle)'
        elif piece.get('Prefunc') or piece.get('Postfunc'):
            keep[name] = 'code runs while it draws (Prefunc/Postfunc)'
    # The weapon's tables, through self or a local name for its table (local stbl = E_GetTable(self)).
    every = re.search(r'pairs\s*\(\s*(?!SWEP\b)\w+\.%s\b' % table, code) or \
        re.search(r'\b(?!SWEP\b)\w+\.%s\s*\[\s*[A-Za-z_]' % table, code) or \
        re.search(r'=\s*(?!SWEP\b)\w+\.%s\s*(?:\n|;|$)' % table, code)
    if every:
        touched = set(elements)
    else:
        touched = set(re.findall(r'\b(?!SWEP\b)\w+\.%s\s*\[\s*["\']([^"\']+)["\']\s*\]' % table, code))
        touched |= set(re.findall(r'\b(?!SWEP\b)\w+\.%s\.([A-Za-z_]\w*)' % table, code))
        # Names built in code (self.VElements["casing"..i]): every part starting with that text.
        for prefix in set(re.findall(r'\b(?!SWEP\b)\w+\.%s\s*\[\s*["\']([^"\']*)["\']\s*\.\.' % table, code)):
            touched |= {name for name in elements if name.startswith(prefix)}
        touched &= set(elements)
    # A clip plane the code may move can't be cut into the mesh: its part stays in SCK.
    for name, piece in elements.items():
        if piece.get('type') == 'ClipPlane' and name in touched and piece.get('rel') in elements:
            keep[piece['rel']] = 'cut by a clip plane the code moves'
    # Parts attached to a moving part move with it.
    moving = {n for n in touched if elements[n].get('type') == 'Model'}
    changed = True
    while changed:
        changed = False
        for name, piece in elements.items():
            if name not in moving and piece.get('type') == 'Model' and piece.get('rel') in moving:
                moving.add(name)
                changed = True
    # Code that uses a part's own clientside model (e.g. tracers start at it) needs the SCK part;
    # code that only bonemerges it onto the viewmodel makes it a bonemerged part.
    merged_by_code, used = model_uses(code, table, elements)
    if not view:
        merged_by_code, used = set(), used | merged_by_code
    for name in used:
        keep[name] = 'its clientside model is used by code'
    for name in merged_by_code:
        if elements[name].get('type') == 'Model':
            elements[name]['bonemerge'] = True
    # ZS's BulletHide shows/hides magazine rounds by name (weapon_zs_base HideSCKModel).
    if view:
        block = re.search(r'SWEP\.BulletHide\s*=\s*(\{.*?\n\})', code, re.S)
        if block:
            for name in re.findall(r'["\']([^"\']+)["\']', block.group(1)):
                if name in elements:
                    keep.setdefault(name, 'shown/hidden by ammo count')
        # The same from the game read, which includes values a weapon inherits (weapon_zs_base
        # HideSCKModel and DrawLasers, weapon_zs_basemelee swing trails use the part's model).
        for field, reason in (('BulletHide', 'shown/hidden by ammo count'), ('LaserAttachment', 'a laser starts at it'),
                              ('SwingTrailParent', 'the swing trail follows it')):
            for name in strings_in((look or {}).get(field)):
                if name in elements:
                    keep.setdefault(name, reason)
    return keep, moving - set(keep)


def size_of(piece):
    return [float(x) for x in piece.get('size', [1, 1, 1])]


def size_variants(elements, names):
    """The rest sizes weapon code switches moving parts between (e.g. a sword and a glaive form):
    each part's own size, plus every other size field the weapon keeps on its parts
    (def_size_glaive, ...). One {part: size} per variant, the parts' own sizes first. The bake makes
    each variant's mesh, so every rest shape is drawn at bone scale 1 (a bone that scales shades a
    little darker, measured)."""
    fields = sorted({k for n in names for k, v in elements[n].items()
                     if k != 'size' and 'size' in k.lower() and not k.lower().startswith('last')
                     and isinstance(v, list) and len(v) == 3})
    out = [{n: size_of(elements[n]) for n in names}]
    same = lambda a, b: all(abs(x - y) < 1e-5 for n in a for x, y in zip(a[n], b[n]))
    for field in fields:
        variant = {}
        for n in names:
            v = elements[n].get(field)
            usable = isinstance(v, list) and len(v) == 3 and all(isinstance(x, (int, float)) and abs(x) > 1e-4 for x in v)
            variant[n] = [float(x) for x in v] if usable else size_of(elements[n])
        if not any(same(variant, o) for o in out):
            out.append(variant)
    return out


def root_of(elements, name):
    seen = set()
    while elements[name].get('rel') and elements[name]['rel'] in elements and name not in seen:
        seen.add(name)
        name = elements[name]['rel']
    return name


def ancestors_of(elements, names):
    out = set()
    for name in names:
        probe = elements.get(name, {}).get('rel')
        while probe and probe in elements and probe not in out:
            out.add(probe)
            probe = elements[probe].get('rel')
    return sorted(out - set(names))


def mode_parts(look, view):
    """One look in one mode: what SCK keeps drawing ('keep', with the 'parents' it needs as anchors),
    the parts the bake takes ('parts') and which of them weapon code moves ('moving'), or
    'notBaked' with the reason."""
    elements = look.get('VElements' if view else 'WElements') or {}
    rules = look.get('overrides') or {}
    keep, moving = left_for_sck(elements, weapon_code(look), view, look)
    forced = set(rules.get('bake', []))
    for name in list(keep):
        if (name in forced or '*' in forced) and keep[name] in CODE_REASONS and keep[name] != 'bonemerged':
            del keep[name]
    # "bake" also says a part the code seems to move never does: it's baked in place.
    moving = set() if '*' in forced else moving - forced
    for name in rules.get('keep', []):
        if name in elements:
            keep[name] = 'kept by the settings'
    for name in (look.get('autoKeep') or {}).get('v' if view else 'w', []):
        if name in elements:
            keep[name] = 'kept automatically after the test (it looked different from SCK, or weapon code changed it)'
    # A material weapon code makes while playing ("!name", not there when the game was read) can't
    # be copied: SCK keeps drawing that part.
    for name, piece in elements.items():
        material = (piece.get('material') or '').lower()
        if piece.get('type') == 'Model' and name not in keep and material.startswith('!') and \
                runtime_material_vmt(material.lstrip('!')) is None:
            keep[name] = 'its material is made by code while playing'
    if B.opt['map_materials'] == 'keep':
        for name, piece in elements.items():
            if piece.get('type') == 'Model' and name not in keep and piece.get('material') and is_map_material(piece['material']):
                keep[name] = 'map material (map_materials = keep)'
    info = {'elements': elements, 'keep': keep, 'parents': ancestors_of(elements, keep), 'parts': [], 'moving': []}
    mode = 'view' if view else 'world'
    if not rules.get(mode, B.opt[mode]):
        info['notBaked'] = 'turned off in the settings'
        return info
    vm_bones = None
    # The model whose bones the parts hang on: the viewmodel, or an entity's own model (a weapon's
    # world parts hang on whoever holds it, so those are left alone).
    if view:
        bone_model = look.get('ViewModel')
    else:
        bone_model = look.get('Entity') and not look.get('Props') and (look.get('WorldModel') or look.get('BoneModel'))
    if bone_model:
        path = bone_model.lower()
        if path not in B.vm_bones:
            try:
                B.vm_bones[path] = {b.name.lower() for b in native_mdl(path).bones}
            except Exception:
                B.vm_bones[path] = None
                B.issues.append({'kind': 'viewModelUnreadable', 'path': path})
        vm_bones = B.vm_bones[path]

    def drawable(name):
        # SCK draws nothing for a part whose rel chain breaks or loops, or whose bone the model it
        # hangs on lacks (GetSCKElementOrientation returns nil; bone names match in any case).
        seen = set()
        while elements[name].get('rel'):
            if name in seen or elements[name]['rel'] not in elements:
                return False
            seen.add(name)
            name = elements[name]['rel']
        bone = elements[name].get('bone') or (None if view else 'ValveBiped.Bip01_R_Hand')
        return bool(bone) and (vm_bones is None or bone.lower() in vm_bones)

    for name, piece in elements.items():
        if name in keep or piece.get('type') != 'Model':
            continue
        if piece.get('transformOnly') or not piece.get('model'):
            continue
        if not drawable(name):
            continue
        if piece.get('hide') or (piece.get('color') or [255] * 4)[3] == 0:
            # SCK draws nothing for it now, but weapon code may show it while playing (the Striker's
            # energy blade fades in): SCK keeps it, so it shows exactly when SCK would show it.
            keep[name] = 'hidden or see-through at zero when read (code may show it)'
            continue
        # SCK only draws a part whose model the game has (fast_exist in cl_sck.lua). A model the
        # game has but the bake can't read (e.g. from a game only some players mount) stays SCK's.
        if B.in_game['models'].get(piece['model'].lower()) is False:
            B.issues.append({'kind': 'missingModel', 'path': piece['model']})
            continue
        if find(piece['model']) is None:
            B.issues.append({'kind': 'unreadableModel', 'path': piece['model']})
            keep[name] = "the game has its model, the bake can't read it"
            continue
        info['parts'].append(name)
    # Bonemerged parts follow the skeleton they're merged onto (bones of their own in the model). A
    # part whose bones weapon code sets (bbp, e.g. CustomBoneMergeMatching) is baked the same way;
    # in game its bones copy a hidden prop the runtime sets up exactly as SCK does, code included.
    info['merged'] = []
    for name in list(info['parts']):
        if elements[name].get('bonemerge') or elements[name].get('bbp'):
            why = merge_problem(elements[name]) or (view and under_hands(look, elements[name]))
            if why:
                info['parts'].remove(name)
                keep[name] = why
            else:
                info['merged'].append(name)
    # The baked parts are drawn before the ones SCK keeps. A part SCK draws after a kept model would
    # look different when either of the two doesn't write depth (see-through, blended or faded): the
    # later one paints over the kept one, or the kept one over it. Such a part stays SCK's too.
    order = (B.orders.get(look.get('sourceWeapon')) or {}).get(look.get('viewOrder', 'v') if view else 'w') or []
    after_kept = after_kept_blended = False
    drawn = lambda p: p.get('type') == 'Model' and not p.get('hide') and (p.get('color') or [255] * 4)[3] > 0
    for name in order:
        if name in keep and drawn(elements.get(name) or {}):
            after_kept = True
            after_kept_blended = after_kept_blended or part_blended(elements[name])
        elif name in info['parts'] and after_kept and (after_kept_blended or part_blended(elements[name])):
            info['parts'].remove(name)
            if name in info['merged']:
                info['merged'].remove(name)
            keep[name] = 'SCK draws it after a part it keeps, and the order shows'
            after_kept_blended = after_kept_blended or part_blended(elements[name])
    info['parents'] = ancestors_of(elements, keep)
    info['moving'] = [n for n in info['parts'] if n in moving and n not in info['merged']]
    # Every part weapon code touches is checked while drawing (a bonemerged part follows the skeleton,
    # not the table, but its colour or material can still change).
    info['checked'] = [n for n in info['parts'] if n in moving]
    # One part: SCK draws that one prop as cheaply as a baked model would be drawn, so there's
    # nothing to gain (unless it covers the weapon's own model, which the baked draw then skips).
    if len(info['parts']) == 1 and not covers_own_model(look, info, 'v' if view else 'w'):
        keep[info['parts'][0]] = 'the only part: SCK draws one prop as cheaply'
        info['parts'], info['merged'], info['moving'], info['checked'] = [], [], [], []
        info['parents'] = ancestors_of(elements, keep)
        info['notBaked'] = 'only one part'
        return info
    if not info['parts']:
        info['notBaked'] = 'no parts to bake'
    return info


def merge_problem(piece):
    """Why a bonemerged part has to stay in SCK, or None. Resized: what the engine does with a
    render scale on a bonemerged model isn't measured. Eyes: the eye shader needs the model's own
    eyeball data. (Flexes are fine: SCK's prop sits at neutral flexes, the base mesh.)"""
    if any(abs(float(s) - 1) > 1e-4 for s in piece.get('size', [1, 1, 1])):
        return 'bonemerged and resized'
    native = native_mdl(piece['model'])
    if any(getattr(m, 'eyeballs', None) for part in native.body_parts for m in part.models):
        return 'bonemerged, with eyes'
    return None


def under_hands(look, piece):
    """Why a bonemerged view part has to stay in SCK, if it's a hands model on a weapon that draws the
    player's hands: both sit on exactly the same surface (The Lost's burnt arms on the Sin), and SCK
    draws it before the hands, so what shows depends on each player's hands model. A baked copy comes
    out a hair off that surface and shows through in patches."""
    if not look.get('UseHands'):
        return None
    model = (piece.get('model') or '').lower()
    hands = B.in_game.get('hands')
    if model in hands if hands else re.search(r'(^|/)c_arms', model):
        return 'bonemerged under the player\'s own hands'
    return None


MDL_FLAGS_OFFSET = 152  # studiohdr_t.flags
USES_ENV_CUBEMAP, USES_FB_TEXTURE, USES_BUMPMAPPING = 0x2, 0x20, 0x80


def source_flags(path):
    """A prop's own header flags. What the engine does around a model's draw follows them, not its
    materials: with USES_ENV_CUBEMAP it binds the cubemap where the model is (without, env_cubemap
    shows whichever was bound last), with USES_FB_TEXTURE it copies the screen first (without, a
    Refract material shows the last copy). Many HL2 props were compiled without them."""
    key = (path or '').lower()
    if key not in B.flag_cache:
        try:
            B.flag_cache[key] = int(native_mdl(key).header.flags)
        except Exception:
            B.flag_cache[key] = 0
    return B.flag_cache[key]


def model_flags(materials):
    """The header flags studiomdl sets from a model's materials, which it can't read here (they are
    in the game's packs, or made by the bake). Without USES_ENV_CUBEMAP the engine binds no cubemap
    for the model and its env_cubemap parts show whichever was bound last, which changes from frame
    to frame; old props compiled without it get it here (measured: closer to SCK, and steady).
    USES_FB_TEXTURE is left to the runtime, which copies the screen only before the passes whose
    props ask for it (source_flags)."""
    flags = 0
    for name in materials:
        text = re.sub(r'//[^\n]*', '', material_text(name.lower().replace('\\', '/').lstrip('!')))
        if re.search(r'"?\$envmap"?\s+"?env_cubemap', text, re.I):
            flags |= USES_ENV_CUBEMAP
        if re.search(r'"?\$(bumpmap|normalmap)"?\s+"?[^"\s]', text, re.I):
            flags |= USES_BUMPMAPPING
    return flags


def covers_own_model(look, info, key):
    """Does a baked part cover the weapon's own viewmodel ('v') or world model ('w') whole: a
    bonemerged copy of that same model, unscaled and opaque? SCK draws it after the model, on exactly
    the same surface, so the model never shows. The baked copy's bones come out a hair different
    (its own compiled bind pose), so drawn over the model it would flicker with it: the baked draw
    leaves the covered model out instead."""
    own = (look.get('ViewModel') if key == 'v' else look.get('WorldModel')) or ''
    if not own:
        return False
    for name in info.get('merged') or []:
        piece = info['elements'].get(name) or {}
        if name in info.get('keep', {}) or (piece.get('model') or '').lower() != own.lower():
            continue
        if any(abs(float(s) - 1) > 1e-4 for s in piece.get('size', [1, 1, 1])) or part_blended(piece) or \
                clips_of(info['elements'], name):
            continue
        override = override_of(piece)
        materials = [override.lower().replace('\\', '/').lstrip('!')] if override else model_materials(piece['model'], piece.get('skin'))
        if any(see_through(m) for m in materials):
            continue
        return True
    return False


def merged_rows(gid, elements, name, bone_map, order_index):
    """A bonemerged part's triangles: the file's bind pose, each vertex with its bone weights."""
    piece = elements[name]
    component = load(piece['model'])
    override = override_of(piece)
    tint = piece.get('color') or [255] * 4
    fullbright = bool(piece.get('surpresslightning')) and not piece.get('_unlitPass')

    def material_of(native_path):
        return material_name(gid, override or skin_material(component, native_path, piece.get('skin')), tint, fullbright)
    root = component['native'].bones[0].name
    rows = []
    for obj in select_meshes(component, piece.get('bodygroup')):
        rows += mesh_rows(obj, obj.matrix_world, material_of, None, order_index, None, root, False, name, 0.0, skin=bone_map)
    return rows


def rel_frame(elements, name, cache):
    """A part's frame relative to its root part: the SCK offsets down the rel chain, without the
    root's own offset from its bone (the runtime applies that from the weapon's table)."""
    if name not in cache:
        piece = elements[name]
        parent = piece.get('rel')
        if not parent:
            cache[name] = Matrix.Identity(4)
        else:
            pos = piece.get('pos', [0, 0, 0])
            cache[name] = rel_frame(elements, parent, cache) @ Matrix.Translation(Vector((pos[0], -pos[1], pos[2]))) @ \
                rotation(piece.get('angle', [0, 0, 0]))
    return cache[name]


def clips_of(elements, name):
    # SCK clip planes on a part (position_element: at most two).
    return [p for p in elements.values() if p.get('type') == 'ClipPlane' and p.get('rel') == name][:2]


def part_signature(elements, name, cache):
    """Everything about a part that shapes its geometry, relative to its root part."""
    piece = elements[name]
    r = lambda values, n=4: tuple(round(float(v), n) for v in values)
    override = (piece.get('material') or '').lower().lstrip('!')
    # How the part is drawn (its pass): looks that share a model share its passes, which are set
    # up from the first look, so they must agree on lighting off, blending and screen reading.
    drawn = override_of(piece) if piece.get('type') == 'Model' else None
    materials = [drawn.lower().replace('\\', '/').lstrip('!')] if drawn else \
        (model_materials(piece['model'], piece.get('skin')) if piece.get('model') else [])
    way = (bool(piece.get('surpresslightning')), any(blended(m) for m in materials), any(reads_screen(m) for m in materials))
    # Clip planes all cut at once, so their order (pairs() order, which differs between a weapon's
    # tier copies) doesn't change the shape.
    return (name, root_of(elements, name), piece['model'].lower(), json.dumps(piece.get('bodygroup') or {}, sort_keys=True),
            tuple(r(row) for row in rel_frame(elements, name, cache)), r(piece.get('size', [1, 1, 1])), bool(piece.get('nocull')),
            tuple(sorted((r(c.get('pos', [0, 0, 0])), r(c.get('angle', [0, 0, 0]), 3)) for c in clips_of(elements, name))),
            bool(override) and blended(override), int((piece.get('color') or [255] * 4)[3]), bool(piece.get('flexmdl'))) + way + \
        (json.dumps({k: r(v, 3) for k, v in piece['pose'].items()}, sort_keys=True) if piece.get('pose') else None,)


def twin_signature(elements, name, cache):
    """Where and what shape a part draws, whatever its name or material: parts with the same one are
    drawn exactly on top of each other."""
    root = elements[root_of(elements, name)]
    r = lambda values: tuple(round(float(v), 4) for v in values)
    shape = part_signature(elements, name, cache)
    return (root.get('bone'), r(root.get('pos', [0, 0, 0])), r(root.get('angle', [0, 0, 0]))) + shape[2:8] + shape[10:11]


FAR_LIGHT = 32  # units: further than this from the part, SCK's light point can be in another room


def light_offset(piece):
    """How far from where SCK draws a part the engine takes its lighting: the prop's origin plus the
    model's $illumposition, a point in the model's own units that SCK's scale doesn't shrink (the
    part itself is drawn shrunk around the origin)."""
    path = (piece.get('model') or '').lower()
    if piece.get('type') != 'Model' or not path:
        return 0.0
    if path not in B.light_cache:
        try:
            B.light_cache[path] = [float(x) for x in native_mdl(path).header.illumination_position]
        except Exception:
            B.light_cache[path] = [0.0, 0.0, 0.0]
    illum = B.light_cache[path]
    size = size_of(piece)
    return math.sqrt(sum((illum[i] * (1 - size[i])) ** 2 for i in range(3)))


def model_materials(model_path, skin):
    """The materials a prop draws with (its own, through its skin), without importing it."""
    key = (model_path.lower(), int(skin or 0))
    if key not in B.mat_cache:
        native = native_mdl(model_path)
        comp = {'skinFamilies': [[str(getattr(m, 'name', m)) for m in g] for g in native.skin_groups],
                'materialPaths': list(native.materials_paths)}
        out = []
        for m in native.materials:
            name = str(getattr(m, 'name', m)).replace('\\', '/')
            for folder in comp['materialPaths'] or ['']:
                candidate = (folder.replace('\\', '/').strip('/') + '/' + name).strip('/').lower()
                if find('materials/' + candidate + '.vmt') is not None:
                    out.append(skin_material(comp, candidate, skin))
                    break
        B.mat_cache[key] = out
    return B.mat_cache[key]


def part_blended(piece):
    """Does SCK draw this part blended (see-through), so that draw order changes how it looks?"""
    if (piece.get('color') or [255] * 4)[3] < 250:
        return True
    override = override_of(piece)
    if override:
        return blended(override.lower().replace('\\', '/').lstrip('!'))
    return any(blended(m) for m in model_materials(piece['model'], piece.get('skin')))


def shape_key(ident, look):
    """Looks with the same key share one model. SCK's draw order isn't part of it: it comes from
    pairs() over each class's own table, so a weapon's tier copies draw the same parts in another
    order by chance. They share the first look's model and its order (draw_layers), and each look is
    still tested against its own SCK (measured: the copies match as closely as the base)."""
    key = [] if B.opt['skins'] else [ident]
    for view in (True, False):
        info = mode_parts(look, view)
        cache = {}
        key.append(tuple(sorted(part_signature(info['elements'], n, cache) for n in info['parts'])))
        key.append(json.dumps(size_variants(info['elements'], info['moving']), sort_keys=True) if info['moving'] else None)
    rules = look.get('overrides') or {}
    key.append((rules.get('simplify_view'), rules.get('simplify_world'), json.dumps(rules.get('skins'), sort_keys=True),
                rules.get('light_groups'), rules.get('light_radius')))
    if not any(key[i] for i in (-5, -3)):
        key.append(ident)  # nothing to bake: a group of its own, so the log names each look and why
    return tuple(key)


def skin_looks(looks):
    """The extra colour schemes the settings add (skin_<name> = old > new): copies of the first
    look with those materials swapped, baked as more skins of the same model."""
    out = []
    first_id, first = looks[0]
    for name, swaps in sorted(((first.get('overrides') or {}).get('skins') or {}).items()):
        copy, changed = json.loads(json.dumps(first)), False
        for table in ('VElements', 'WElements'):
            for el in (copy.get(table) or {}).values():
                material = (el.get('material') or '').lower().lstrip('!')
                for old, new in swaps:
                    if material and material == old.lower().lstrip('!'):
                        el['material'], changed = new, True
        if not changed:
            continue  # this weapon has none of those materials (e.g. a branch with other parts)
        copy.update(classes=[], skinName=name, swaps=swaps)
        out.append(('%s_%s' % (first_id, re.sub(r'[^a-z0-9_]+', '_', name.lower())), copy))
    return out


def part_rows(gid, elements, name, view, bone_index, order_index, cache, tolerance, own_bone=False, size=None):
    """A part's triangles in its root part's frame, as SCK draws it. own_bone: in the part's own
    frame instead (sized, not placed), for a part on its own bone (the runtime places it). size:
    another size than the table's (a moving part's other rest shape)."""
    piece = elements[name]
    component = load(piece['model'])
    size = size or piece.get('size', [1, 1, 1])
    frame = Matrix.Identity(4) if own_bone else rel_frame(elements, name, cache)
    place = frame @ Matrix.Diagonal(Vector((*size, 1)))
    override = override_of(piece)
    tint = piece.get('color') or [255] * 4
    # Fullbright: an unlit copy of the material, or (_unlitPass) the material itself drawn with the
    # engine's lighting off, as SCK does, where a copy can't look the same.
    fullbright = bool(piece.get('surpresslightning')) and not piece.get('_unlitPass')

    def material_of(native_path):
        path = override or skin_material(component, native_path, piece.get('skin'))
        return material_name(gid, path, tint, fullbright)

    deltas, root_bone = drawn_pose(component, piece['model'], bool(piece.get('flexmdl')), piece.get('pose'))
    inversed = view and size[0] < 0
    # Where the engine lights this prop in SCK: its origin plus the model's $illumposition, turned
    # with it but not scaled. None when that is far off (SCK's lighting glitch, not copied).
    if light_offset(piece) <= FAR_LIGHT:
        illum = Vector(B.light_cache.get(piece['model'].lower()) or (0, 0, 0))
        B.part_light[(bone_index, name)] = frame @ illum
    else:
        B.part_light[(bone_index, name)] = None
    rows = []
    for obj in select_meshes(component, piece.get('bodygroup')):
        rows += mesh_rows(obj, place @ obj.matrix_world, material_of, bone_index, order_index, deltas, root_bone, inversed, name,
                          tolerance)
    clips = clips_of(elements, name)
    if clips:
        planes = []
        for clip in clips:
            cpos = clip.get('pos', [0, 0, 0])
            point = frame @ Vector((cpos[0], -cpos[1], cpos[2]))
            normal = (frame.to_3x3() @ rotation(clip.get('angle', [0, 0, 0])).to_3x3() @ Vector((0, 0, 1))).normalized()
            planes.append((normal, normal.dot(point)))
        rows = clip_rows(rows, planes)
        if piece.get('nocull'):
            # Clipped nocull parts are drawn a second time with front faces culled: the inside shows.
            rows += [(t[0], list(reversed(t[1])), t[2], t[3]) for t in rows]
    return rows


def look_material(gid, info, src):
    """The material one look gives a part's source material (its override, tint, skin, lighting)."""
    name, native = src
    piece = info['elements'][name]
    component = load(piece['model'])
    path = override_of(piece) or skin_material(component, native, piece.get('skin'))
    return material_name(gid, path, piece.get('color') or [255] * 4, bool(piece.get('surpresslightning')) and not piece.get('_unlitPass'))


def part_natives(piece):
    """The source materials a part's meshes use."""
    out = []
    for obj in select_meshes(load(piece['model']), piece.get('bodygroup')):
        for m in obj.data.materials:
            native = str(m.get('full_path', m.name)) if m else 'models/debug/debugwhite'
            if native not in out:
                out.append(native)
    return out or ['models/debug/debugwhite']


class TooManySkins(Exception):
    """A part's colour variants alone exceed a model's materials: the looks are split up."""


def bake_group(gid, looks):
    """One model for looks with the same shape: view and world parts, a skin per look's colours.
    Returns the manifest entry."""
    looks = looks + skin_looks(looks)
    B.part_light = {}
    modes = {key: [mode_parts(look, view) for _, look in looks] for key, view in (('v', True), ('w', False))}
    B.blend_parts = {n for key in modes for info in modes[key] for n, el in info['elements'].items()
                     if isinstance(el, dict) and (el.get('color') or [255] * 4)[3] < 255}

    def piece_of(key, part):
        # A part's table entry ('s': a part view and world share).
        for info in modes['v' if key == 's' else key[0]]:
            piece = info['elements'].get(part)
            if piece and piece.get('model'):
                return piece
        return {}

    def copies_screen(key, part):
        # Does the engine copy the screen before SCK draws this prop: its header asks for it, or its
        # material override (SetMaterial) reads the screen (measured: the Barrage's Refract booth
        # window has neither and shows an older copy).
        piece = piece_of(key, part)
        override = override_of(piece) if piece else None
        if override and reads_screen(override.lower().replace('\\', '/').lstrip('!')):
            return True
        return bool(source_flags(piece.get('model')) & USES_FB_TEXTURE)
    rep = looks[0][1]
    rules = rep.get('overrides') or {}
    tolerance = {'v': rules.get('simplify_view', B.opt['simplify_view']), 'w': rules.get('simplify_world', B.opt['simplify_world'])}
    folder = B.folder
    entry = {'model': 'models/%s/%s.mdl' % (folder, gid.lower()), 'bones': [], 'groups': [], 'looks': []}
    if not modes['v'][0]['parts'] and not modes['w'][0]['parts']:
        print('SCK_BAKE_GROUP %s: nothing to bake (view: %s, world: %s), SCK draws it as before' % (
            gid, modes['v'][0].get('notBaked'), modes['w'][0].get('notBaked')), flush=True)
        return entry
    for look_id, look in looks:
        if look.get('skinName'):
            entry['looks'].append({'id': look_id, 'classes': [], 'skinName': look['skinName'], 'swaps': look['swaps']})
        else:
            entry['looks'].append({'id': look_id, 'classes': look.get('classes') or [look.get('sourceWeapon')],
                                   'hand': look.get('hand')})
            if look.get('Props'):
                # A recorded look has no SCK table in the game: the baked draw places its bones from
                # this one (the props as recorded, without their poses, which are in the model).
                entry['looks'][-1]['propTable'] = {n: {k: v for k, v in e.items() if k != 'pose'}
                                                   for n, e in (look.get('WElements') or {}).items()}
    orders = {key: (B.orders.get(rep['sourceWeapon']) or {}).get(rep.get('viewOrder', 'v') if key == 'v' else key) or []
              for key in ('v', 'w')}
    order_of = lambda key, name: orders[key].index(name) if name in orders[key] else len(orders[key])
    # Parts weapon code moves: each on a bone of its own per mode, never shared between view and
    # world, with a mesh for every rest size the code switches it between.
    moving = {key: set(modes[key][0]['moving']) for key in ('v', 'w')}
    merged = {key: set(modes[key][0].get('merged') or []) for key in ('v', 'w')}
    variants = {key: size_variants(modes[key][0]['elements'], modes[key][0]['moving']) if moving[key] else [{}]
                for key in ('v', 'w')}

    # Fullbright parts whose material an unlit copy can't show exactly keep their material and are
    # drawn in draws of their own with the engine's lighting off, as SCK draws them.
    unlit = {'v': set(), 'w': set()}
    for key in ('v', 'w'):
        info = modes[key][0]
        for name in info['parts']:
            piece = info['elements'][name]
            if piece.get('surpresslightning'):
                component = load(piece['model'])
                paths = [override_of(piece) or skin_material(component, n, piece.get('skin')) for n in part_natives(piece)]
                if not all(unlit_copy_exact(p) for p in paths):
                    unlit[key].add(name)
        for m in modes[key]:
            for name in unlit[key]:
                if name in m['elements']:
                    m['elements'][name]['_unlitPass'] = True
    # Parts drawn another way than the rest (engine lighting off, or see-through with render.SetBlend)
    # get draws of their own, in SCK's order: a 'kind' per part, None for the usual way.
    alpha_of = {key: {n: int((modes[key][0]['elements'][n].get('color') or [255] * 4)[3]) for n in modes[key][0]['parts']}
                for key in ('v', 'w')}

    def pass_kind(key):
        def kind(t):
            k = (t[3][0] in unlit[key], min(255, alpha_of[key].get(t[3][0], 255)))
            return None if k == (False, 255) else k
        return kind
    unlit_kind = pass_kind

    # Every look's material for each (part, source material): the skins.
    tuples = {'v': {}, 'w': {}}
    for key in ('v', 'w'):
        info = modes[key][0]
        for name in info['parts']:
            for native in part_natives(info['elements'][name]):
                tuples[key][(name, native)] = tuple(look_material(gid, m, (name, native)) for m in modes[key])
    mats = lambda key, name: {s[1]: m for s, m in tuples[key].items() if s[0] == name}

    # Exact twins (same shape in the same place, e.g. a copy with another material): SCK's later one
    # covers the earlier. On one bone cull_hidden removes the covered faces; when either is a moving
    # part (bones of their own) both stay and the later one is drawn later (draw_layers).
    twin_level = {}
    for key in ('v', 'w'):
        info, cache, seen = modes[key][0], {}, {}
        twin_level[key] = {}
        for name in sorted(info['parts'], key=lambda n: order_of(key, n)):
            if name in merged[key]:
                continue
            earlier = seen.setdefault(twin_signature(info['elements'], name, cache), [])
            if any(n in moving[key] or name in moving[key] for n in earlier):
                twin_level[key][name] = 1 + max(twin_level[key].get(n, 0) for n in earlier)
            earlier.append(name)

    # SCK's blend order (see draw_layers) per mode; with layers the modes stay apart.
    pseudo = lambda key: [(m[0], None, order_of(key, s[0]), s) for s, m in tuples[key].items()]
    layered = any(len(draw_layers(pseudo(key), unlit_kind(key), twin_level[key])) > 1 for key in ('v', 'w'))

    # Parts in both modes: stored once. Same root and placement: on the root's bone. Same part
    # placed or sized differently: on its own bone, which the runtime sets with SCK's full maths.
    sig = {}
    for key in ('v', 'w'):
        info = modes[key][0]
        cache = {}
        sig[key] = {n: part_signature(info['elements'], n, cache) for n in info['parts']}
    shared, own = set(), set()
    if not layered and B.opt['share_parts']:
        ev, ew = modes['v'][0]['elements'], modes['w'][0]['elements']
        for n in sig['v']:
            if n not in sig['w'] or mats('v', n) != mats('w', n) or n in moving['v'] or n in moving['w'] or \
                    n in merged['v'] or n in merged['w']:
                continue
            # Negative X size: SCK turns a view part's culling around (it shows its outside) but not a
            # world part's (inside out), so the two modes draw different faces of it.
            if float((ev[n].get('size') or [1, 1, 1])[0]) < 0:
                continue
            if sig['v'][n] == sig['w'][n]:
                shared.add(n)
                continue
            if not B.opt['own_bones']:
                continue
            pv, pw = ev[n], ew[n]
            sv, sw = [float(x) for x in pv.get('size', [1, 1, 1])], [float(x) for x in pw.get('size', [1, 1, 1])]
            content = lambda p, e: (p['model'].lower(), json.dumps(p.get('bodygroup') or {}, sort_keys=True), bool(p.get('nocull')),
                                    tuple((tuple(c.get('pos', [0, 0, 0])), tuple(c.get('angle', [0, 0, 0]))) for c in clips_of(e, n)))
            # Same size in both: the part is baked at that size and its bone only places it. A bone
            # that scales would darken the lighting (the engine doesn't re-normalize normals on it).
            if content(pv, ev) == content(pw, ew) and sv == sw and min(sv) > 0:
                own.add(n)

    # Bones: the root parts, then one per part on its own bone, then one per moving part, then the
    # bones of bonemerged parts.
    bones = []
    for key in ('v', 'w'):
        info = modes[key][0]
        for name in info['parts']:
            if name in own or name in moving[key] or name in merged[key]:
                continue
            root = root_of(info['elements'], name)
            if root not in [b['element'] for b in bones if not b['part']]:
                bones.append({'name': root, 'element': root, 'part': False})
    for n in sorted(own):
        bones.append({'name': 'p:' + n, 'element': n, 'part': True})
    for key in ('v', 'w'):
        for n in modes[key][0]['moving']:
            bones.append({'name': 'm%s:%s' % (key, n), 'element': n, 'part': True, 'mode': key, 'moving': True,
                          'sizes': [v[n] for v in variants[key]]})
    index = {(b['element'], b['part'], b.get('mode')): i for i, b in enumerate(bones)}
    # A bonemerged part: one bone per bone of its file. In game each copies the bone of the same name
    # on the skeleton the part is merged onto; a bone that skeleton lacks follows its own parent (or,
    # at the root, where SCK puts the part) as posed in the file's drawn pose: the engine's bonemerge.
    # Parts of the same file share its bones (they'd follow the very same skeleton bones), which keeps
    # e.g. a body and its see-through copy within the per-model bone limit.
    # A part whose bones code sets (bbp) has bones of its own ('proxy': they copy the hidden prop).
    bind_of, merge_map, files = {}, {}, {}
    for key in ('v', 'w'):
        for n in modes[key][0]['merged']:
            piece = modes[key][0]['elements'][n]
            path = piece['model'].lower()
            proxy = bool(piece.get('bbp'))
            file_key = (key, path, n if proxy else None)
            if file_key in files:
                merge_map[(key, n)] = files[file_key]
                continue
            native = native_mdl(piece['model'])
            rest, bind = native_rest(native), native_bind(native)
            drawn = B.poses.get(path) or {}
            pose = lambda b: Matrix((drawn[b][0:4], drawn[b][4:8], drawn[b][8:12], (0, 0, 0, 1))) if b in drawn else rest[b]
            tag = 'g%s%d' % (key, len([f for f in files if f[0] == key]))
            files[file_key] = merge_map[(key, n)] = {}
            for bone in native.bones:
                parent = native.bones[bone.parent_id].name if bone.parent_id >= 0 else None
                local = pose(parent).inverted() @ pose(bone.name) if parent else pose(bone.name)
                # The engine skins with poseToBone: this bone's bind pose in the model is the same.
                bind_of[len(bones)] = bind[bone.name]
                merge_map[(key, n)][bone.name] = len(bones)
                bones.append(dict({'name': '%s:%s' % (tag, bone.name), 'element': n, 'part': True, 'mode': key,
                                   'merge': bone.name,
                                   'parent': '%s:%s' % (tag, parent) if parent else None,
                                   'local': [round(x, 6) for row in local for x in row]}, **({'proxy': True} if proxy else {})))
    entry['bones'] = bones

    # Geometry from the first look; moving parts also at their other rest sizes ('alt').
    rows, alt = {}, {}
    for key, view in (('v', True), ('w', False)):
        info = modes[key][0]
        cache = {}
        rows[key], alt[key] = [], [[] for _ in variants[key][1:]]
        for name in info['parts']:
            if name in merged[key]:
                rows[key] += merged_rows(gid, info['elements'], name, merge_map[(key, name)], order_of(key, name))
                continue
            if name in moving[key]:
                bone = index[(name, True, key)]
                rows[key] += part_rows(gid, info['elements'], name, view, bone, order_of(key, name), cache, tolerance[key],
                                       own_bone=True, size=variants[key][0][name])
                for k, variant in enumerate(variants[key][1:]):
                    alt[key][k] += part_rows(gid, info['elements'], name, view, bone, order_of(key, name), cache, tolerance[key],
                                             own_bone=True, size=variant[name])
                continue
            if name in own:
                if key == 'v':
                    rows[key] += part_rows(gid, info['elements'], name, view, index[(name, True, None)], order_of(key, name), cache,
                                           tolerance[key], own_bone=True)
                continue
            rows[key] += part_rows(gid, info['elements'], name, view, index[(root_of(info['elements'], name), False, None)],
                                   order_of(key, name), cache, tolerance[key])

    before = len(rows['v']) + len(rows['w'])
    S = [t for t in rows['v'] if t[3][0] in shared or t[3][0] in own]
    V = [t for t in rows['v'] if t[3][0] not in shared and t[3][0] not in own]
    W = [t for t in rows['w'] if t[3][0] not in shared]
    if B.opt['remove_hidden']:
        # Bonemerged parts bend with the skeleton: they neither lose faces nor hide any.
        rigid = lambda part: [t for t in part if len(t[1][0]) <= 4]
        bent = lambda part: [t for t in part if len(t[1][0]) > 4]
        S = cull_hidden(S, S)
        V = cull_hidden(rigid(V), S + rigid(V)) + bent(V)
        W = cull_hidden(rigid(W), S + rigid(W)) + bent(W)
        alt = {key: [cull_hidden(a, a) for a in alt[key]] for key in alt}
    if B.opt['merge_flat']:
        S, V, W = merge_flat_rows(S), merge_flat_rows(V), merge_flat_rows(W)
        alt = {key: [merge_flat_rows(a) for a in alt[key]] for key in alt}

    # Light groups: one model draw is lit from one point, where SCK lights each part at its own; on a
    # shiny part a highlight lands elsewhere when that point is far off. Parts are clustered by where
    # SCK lights them (per bone, at most light_groups clusters, each within light_radius of its
    # centre); every cluster but the main one gets bodygroups and a draw of its own, lit from its
    # centre. Only parts lit the normal way: see-through, fullbright and screen-reading parts stay in
    # the main draw, as do bonemerged ones (their bones are in their file's pose).
    part_cluster, cluster_light = light_clusters(S + V + W, modes, rules)

    # Bodygroups and the draw passes each mode uses (a pass draws the model once, its groups shown).
    groups = []
    if layered:
        passes = {'v': [], 'w': []}
        for key, part in (('v', V), ('w', W)):
            for k, layer in enumerate(draw_layers(part, unlit_kind(key), twin_level[key])):
                groups.append(('%s%d' % (key, k), layer, key))
                passes[key].append([len(groups) - 1])
    else:
        for name, part, key in (('shared', S, 's'), ('view', V, 'v'), ('world', W, 'w')):
            if part:
                groups.append((name, part, key))
        passes = {mode: [[i for i, g in enumerate(groups) if g[2] in ('s', mode)]] for mode in ('v', 'w')}
    if not groups:
        print('SCK_BAKE_GROUP %s: nothing left after removing hidden faces' % gid, flush=True)
        return dict(entry, looks=[])
    # Each light cluster's parts in bodygroups of their own, drawn in passes of their own (see
    # light_clusters). Within a pass they draw first: opaque before a see-through part is always safe.
    group_light = [None] * len(groups)
    if cluster_light:
        split_groups, remap = [], {}
        group_light = []
        for gi, (name, part, key) in enumerate(groups):
            by_cluster = {}
            for t in part:
                by_cluster.setdefault(part_cluster.get((t[1][0][0], t[3][0]), 0), []).append(t)
            remap[gi] = []
            for cid in sorted(by_cluster):
                remap[gi].append((len(split_groups), cid))
                split_groups.append((name if cid == 0 else '%s_l%d' % (name, cid), by_cluster[cid], key))
                group_light.append(cluster_light.get(cid))
        split_passes = {}
        for mode in ('v', 'w'):
            split_passes[mode] = []
            for p in passes[mode]:
                by_cid = {}
                for g in p:
                    for ng, cid in remap[g]:
                        by_cid.setdefault(cid, []).append(ng)
                for cid in sorted(by_cid, key=lambda c: (c == 0, c)):
                    split_passes[mode].append(by_cid[cid])
        groups, passes = split_groups, split_passes

    # A group holding moving parts with more than one rest size gets one submodel per size: the
    # same group with those parts' meshes at that size. The runtime shows the one the table matches.
    group_alts = []
    for _, part, key in groups:
        alts = []
        if key in ('v', 'w') and alt[key]:
            here = {(t[3][0], t[0]) for t in part if t[3][0] in moving[key]}
            if here:
                names = {n for n, _ in here}
                base = [t for t in part if t[3][0] not in names]
                alts = [base + [t for t in a if (t[3][0], t[0]) in here] for a in alt[key]]
        group_alts.append(alts)

    def combo_of(key, src):
        key = 'v' if key == 's' else key[0]
        if src not in tuples[key]:
            tuples[key][src] = tuple(look_material(gid, m, src) for m in modes[key])
        return tuples[key][src]

    # Pieces: one model, unless Source's per-model limits need more (measured with studiomdl: 64
    # materials counting every skin's, 65536 vertices, 128 bones). Then the parts are spread over
    # pieces, each part whole; the runtime draws the pieces together.
    looks_n = len(looks)
    part_tris = {}
    for gi, (_, part, key) in enumerate(groups):
        for sub, tris in enumerate([part] + group_alts[gi]):
            for t in tris:
                part_tris.setdefault(t[3][0], []).append((gi, t, sub))

    def materials_needed(combos):
        return len(combos) + (looks_n - 1) * sum(1 for c in combos if len(set(c)) > 1)

    def cost(name):
        verts, combos, used = set(), set(), set()
        for gi, t, sub in part_tris[name]:
            combo = combo_of(groups[gi][2], t[3])
            combos.add(combo)
            for v in t[1]:
                used.update(vertex_bones(v))
                verts.add((gi, sub, combo, v[0], tuple(round(x, 4) for x in v[1]), tuple(round(x, 3) for x in v[2]),
                           round(v[3][0], 4), round(v[3][1], 4)))
        return len(verts), combos, used

    # Each draw group is a bodygroup, and a model holds at most 32 (Source's MAXSTUDIOBODYPARTS;
    # studiomdl compiles more without a word and the game crashes loading it: the Meow's 46).
    chunks, current, c_verts, c_combos, c_bones, c_groups = [], [], 0, set(), set(), set()
    for name in part_tris:
        v, combos, used = cost(name)
        in_groups = {gi for gi, _, _ in part_tris[name]}
        if materials_needed(combos) > B.opt['max_materials']:
            raise TooManySkins(gid)
        merged_combos, merged_bones, merged_groups = c_combos | combos, c_bones | used, c_groups | in_groups
        if current and (c_verts + v > B.opt['max_vertices'] or materials_needed(merged_combos) > B.opt['max_materials']
                        or len(merged_bones) > B.opt['max_bones'] or len(merged_groups) > B.opt['max_bodygroups']):
            chunks.append(current)
            current, c_verts, merged_combos, merged_bones, merged_groups = [], 0, set(combos), set(used), set(in_groups)
        current.append(name)
        c_verts += v
        c_combos, c_bones, c_groups = merged_combos, merged_bones, merged_groups
    if current:
        chunks.append(current)

    entry['pieces'] = []
    any_skins = False
    for ci, chunk in enumerate(chunks):
        pid = gid if len(chunks) == 1 else '%s_p%d' % (gid, ci + 1)
        members = set(chunk)
        piece_groups = [(name, [t for t in part if t[3][0] in members], key) for name, part, key in groups]
        keep_index = [i for i, g in enumerate(piece_groups) if g[1]]
        local_group = {gi: li for li, gi in enumerate(keep_index)}
        piece_groups = [piece_groups[i] for i in keep_index]
        piece_alts = []
        for li, gi in enumerate(keep_index):
            key = piece_groups[li][2]
            has_moving = key in moving and any(t[3][0] in moving[key] for t in piece_groups[li][1])
            piece_alts.append([[t for t in a if t[3][0] in members] for a in group_alts[gi]] if has_moving else [])
        every_tri = lambda li: piece_groups[li][1] + [t for a in piece_alts[li] for t in a]
        used = {b for li in range(len(piece_groups)) for t in every_tri(li) for v in t[1] for b in vertex_bones(v)}
        # A bonemerged bone the skeleton lacks follows its parent: the whole chain above it is
        # needed, also bones without vertices of their own.
        index_of_bone = {b['name']: i for i, b in enumerate(bones)}
        chain = set()
        for b in list(used):
            parent = bones[b].get('parent')
            while parent in index_of_bone and index_of_bone[parent] not in used:
                used.add(index_of_bone[parent])
                chain.add(index_of_bone[parent])
                parent = bones[index_of_bone[parent]].get('parent')
        used = sorted(used)
        local_bone = {b: i for i, b in enumerate(used)}

        # One material slot per distinct combination of the looks' materials.
        slot_names, base_users = {}, {}
        for li, (_, _, key) in enumerate(piece_groups):
            for t in every_tri(li):
                combo = combo_of(key, t[3])
                if combo not in slot_names:
                    base = combo[0]
                    n = base_users.get(base, 0)
                    base_users[base] = n + 1
                    slot = base if n == 0 else '%s_k%d' % (base, n)
                    if n and slot not in B.vmts:
                        B.vmts[slot] = B.vmts[base] if base in B.vmts else '"patch"\n{\n\t"include" "materials/%s.vmt"\n}\n' % base
                    slot_names[combo] = slot
        varying = [(slot, combo) for combo, slot in slot_names.items() if len(set(combo)) > 1]
        any_skins = any_skins or bool(varying)

        target = B.out / pid
        target.mkdir(parents=True, exist_ok=True)
        # Bones are placed in world space by the runtime; a bonemerged part's bones keep the bind pose
        # of its file, so its vertices (in that pose) follow them the way the engine's bonemerge does.
        skeleton = [(bones[b]['name'], -1, bind_of.get(b, Matrix.Identity(4))) for b in used]
        # The engine lights a model from its origin plus $illumposition; the runtime puts the origin
        # in the middle of the gun (see 'light' below).
        qc = ['$modelname "%s/%s.mdl"' % (folder, pid.lower()), '$cdmaterials ""', '$surfaceprop "weapon"',
              '$illumposition 0 0 0']
        tangents = []
        for li, (name, part, key) in enumerate(piece_groups):
            studios = []
            for k, tris in enumerate([part] + piece_alts[li]):
                smd = name if k == 0 else '%s_%d' % (name, k)
                renamed = [(slot_names[combo_of(key, t[3])],
                            [(local_bone[v[0]],) + tuple(v[1:4]) + (([(local_bone[b], w) for b, w in v[4]],) if len(v) > 4 else ())
                             for v in t[1]]) + tuple(t[2:]) for t in tris]
                write_smd(target / ('%s.smd' % smd), skeleton, renamed, tangents)
                studios.append('\tstudio "%s.smd"' % smd)
            qc.append('$bodygroup "%s"\n{\n%s\n\tblank\n}' % (name, '\n'.join(studios)))
        if tangents:
            (target / ('%s.tangents.json' % pid.lower())).write_text(json.dumps(tangents), encoding='utf-8')
        every_material = set(slot_names.values()) | {m for _, combo in varying for m in combo}
        (target / ('%s.flags.json' % pid.lower())).write_text(json.dumps({'flags': model_flags(every_material)}), encoding='utf-8')
        if varying:
            families = ['\t{ ' + ' '.join('"%s"' % slot for slot, _ in varying) + ' }']
            for k in range(1, looks_n):
                families.append('\t{ ' + ' '.join('"%s"' % combo[k] for _, combo in varying) + ' }')
            qc.append('$texturegroup "skinfamilies"\n{\n' + '\n'.join(families) + '\n}')
        qc.append('$sequence ref "%s.smd" fps 1' % piece_groups[0][0])
        (target / ('%s.qc' % pid.lower())).write_text('\n'.join(qc) + '\n', encoding='ascii')
        piece_passes = {}
        for key in ('v', 'w'):
            piece_passes[key] = [[local_group[g] for g in p if g in local_group] for p in passes[key]]
            piece_passes[key] = [p for p in piece_passes[key] if p]
        # One model is lit from one point, where SCK lights every part at its own (the prop's origin
        # plus its model's $illumposition). The closest one point gets: the average of those, weighted
        # by each part's area, on the bone carrying most of it.
        light = {}
        for key in ('v', 'w'):
            area, weighted = {}, {}
            for gi in {g for p in piece_passes[key] for g in p}:
                if group_light[keep_index[gi]] is not None:
                    continue  # a light group: lit from its own point (pass_light)
                for t in piece_groups[gi][1]:
                    a_, b_, c_ = (v[1] for v in t[1])
                    size = (b_ - a_).cross(c_ - a_).length / 2
                    bone = t[1][0][0]
                    centre = B.part_light.get((bone, t[3][0]))
                    if centre is None:
                        centre = (a_ + b_ + c_) / 3
                    if bone in bind_of:
                        # A bonemerged part's vertices are in its file's pose: into the bone's own frame.
                        centre = bind_of[bone].inverted() @ centre
                    area[bone] = area.get(bone, 0.0) + size
                    weighted[bone] = weighted.get(bone, Vector((0, 0, 0))) + centre * size
            if area:
                main = max(area, key=area.get)
                c = weighted[main] / area[main] if area[main] > 0 else Vector((0, 0, 0))
                light[key] = {'bone': bones[main]['name'], 'pos': [round(c.x, 3), round(c.y, 3), round(c.z, 3)]}
        # The passes of light groups: each lit from its cluster's own point (None: the main point).
        pass_light = {}
        for key in ('v', 'w'):
            out = []
            for p in piece_passes[key]:
                cl = group_light[keep_index[p[0]]] if p else None
                out.append({'bone': bones[cl[0]]['name'], 'pos': [round(cl[1].x, 3), round(cl[1].y, 3), round(cl[1].z, 3)]}
                           if cl else None)
            if any(out):
                pass_light[key] = out
        # Groups whose parts SCK draws with the engine's lighting off (see 'unlit' above).
        kinds = [pass_kind('v' if key == 's' else key[0])(part[0]) if part else None for _, part, key in piece_groups]
        unlit_groups = [li for li, k in enumerate(kinds) if k and k[0]]
        blend = [round(k[1] / 255, 6) if k else 1.0 for k in kinds]
        # Groups that draw the screen behind them: the runtime refreshes the engine's copy of the
        # screen first, so what was drawn before (SCK draws such parts after others) shows through.
        screen = [li for li, (_, part, key) in enumerate(piece_groups)
                  if any(reads_screen(t[0]) and copies_screen(key, t[3][0]) for t in part)]
        # Each pass's place in SCK's draw order (its first part), so the passes of a weapon split
        # over several models are drawn interleaved in that order.
        pass_order = {key: [min((t[2] for g in p for t in piece_groups[g][1]), default=0) for p in piece_passes[key]]
                      for key in ('v', 'w')}
        # (chain: a bone without vertices, there only for the bones below it.)
        entry['pieces'].append({'model': 'models/%s/%s.mdl' % (folder, pid.lower()),
                                'bones': [dict(bones[b], chain=True) if b in chain else bones[b] for b in used],
                                'groups': [g[0] for g in piece_groups], 'passes': piece_passes, 'skins': bool(varying),
                                'variants': [1 + len(a) for a in piece_alts], 'unlit': unlit_groups, 'blend': blend,
                                'screen': screen, 'passOrder': pass_order,
                                'light': light, 'passLight': pass_light,
                                'triangles': sum(len(g[1]) for g in piece_groups)})

    for k, (look_id, look) in enumerate(looks):
        e = entry['looks'][k]
        e['skin'] = k if any_skins else 0
        e['testKeys'] = (look.get('overrides') or {}).get('test_keys')
        # A map material baked with its real texture (map_materials = texture) differs from SCK's
        # map-dependent colour on purpose: the test doesn't count those parts' pixels.
        e['mapParts'] = {key: sorted(n for n in modes[key][k]['parts'] if modes[key][k]['elements'][n].get('material')
                                     and is_map_material(modes[key][k]['elements'][n]['material']))
                         for key in ('v', 'w')} if B.opt['map_materials'] == 'texture' else {'v': [], 'w': []}
        e['mapMaterials'] = bool(e['mapParts']['v'] or e['mapParts']['w'])
        e['farLit'] = {key: sorted(n for n in modes[key][k]['parts'] if light_offset(modes[key][k]['elements'][n]) > FAR_LIGHT)
                       for key in ('v', 'w')}
        e['covers'] = {key: covers_own_model(look, modes[key][k], key) for key in ('v', 'w')}
        for key, mode in (('v', 'view'), ('w', 'world')):
            info = modes[key][k]
            e[mode] = {'baked': not info.get('notBaked'), 'notBaked': info.get('notBaked'),
                       'keep': sorted(info['keep']), 'keepWhy': info['keep'], 'parents': info['parents'],
                       'moving': info['moving'], 'merged': info.get('merged') or [],
                       # What the bake took from each moving part: if weapon code changes any of it
                       # (colour, material, model...), the runtime lets SCK draw the weapon instead.
                       'check': {n: {f: info['elements'][n].get(f) for f in ('model', 'material', 'color', 'skin', 'rel', 'bone')}
                                 for n in info.get('checked', info['moving'])},
                       # Every baked part as the bake read it: the runtime compares the weapon's live
                       # table once (a weapon that builds or swaps its tables in code may differ) and
                       # lets SCK draw it when anything differs.
                       'parts': {n: {f: info['elements'][n].get(f) for f in ('model', 'material', 'color', 'skin', 'rel', 'bone')}
                                 for n in info['parts']}}
    tris = sum(len(g[1]) for g in groups)
    entry['triangles'] = tris
    entry['sourceTriangles'] = before
    n_moving = len(moving['v']) + len(moving['w'])
    print('SCK_BAKE_GROUP %s: %d look%s, %d triangles (of %d), %d piece%s, %d skin%s%s' % (
        gid, len(looks), '' if len(looks) == 1 else 's', tris, before, len(chunks), '' if len(chunks) == 1 else 's',
        len(looks) if any_skins else 1, '' if any_skins and len(looks) > 1 else '',
        ', %d moving parts, %d/%d rest sizes' % (n_moving, len(variants['v']), len(variants['w'])) if n_moving else ''), flush=True)
    return entry


def worker_plan(job_path):
    """Groups the looks by shape (same geometry = one model) and shares the groups out over the
    Blender processes."""
    job = json.loads(Path(job_path).read_text(encoding='utf-8'))
    recipe = worker_setup(job)
    groups, failed = {}, []
    for ident, look in recipe['weapons'].items():
        try:
            groups.setdefault(shape_key(ident, look), []).append(ident)
        except Exception as error:
            traceback.print_exc()
            print('SCK_BAKE_FAIL %s: %r' % (ident, error), flush=True)
            failed.append({'id': ident, 'error': repr(error)})
    lists = [sorted(ids, key=lambda x: (len(x), x)) for ids in groups.values()]

    def cost(ids):
        look = recipe['weapons'][ids[0]]
        parts = len(look.get('VElements') or {}) + len(look.get('WElements') or {})
        return parts + 0.5 * len(ids)

    parts = [[] for _ in range(max(1, min(job['parts'], len(lists))))]
    load_ = [0.0] * len(parts)
    for ids in sorted(lists, key=cost, reverse=True):
        k = load_.index(min(load_))
        parts[k].append(ids)
        load_[k] += cost(ids)
    (Path(job['out']) / 'plan.json').write_text(json.dumps({'parts': parts, 'groups': len(lists), 'failed': failed}, indent=1),
                                                encoding='utf-8')


def worker_bake(job_path, part):
    job = json.loads(Path(job_path).read_text(encoding='utf-8'))
    recipe = worker_setup(job)
    plan = json.loads((Path(job['out']) / 'plan.json').read_text(encoding='utf-8'))
    work = [[(ident, recipe['weapons'][ident]) for ident in ids] for ids in plan['parts'][int(part)]]
    manifest = {'groups': {}, 'classes': {}, 'left': {}}
    while work:
        looks = work.pop(0)
        gid = looks[0][0]
        try:
            entry = bake_group(gid, looks)
        except TooManySkins:
            half = len(looks) // 2
            print('SCK_BAKE_SPLIT %s: %d looks need more materials than one model holds, split in two' % (gid, len(looks)), flush=True)
            work[:0] = [looks[:half], looks[half:]]
            continue
        except Exception as error:
            traceback.print_exc()
            print('SCK_BAKE_FAIL %s: %r' % (gid, error), flush=True)
            continue
        finally:
            forget_models()
        manifest['groups'][gid] = entry
        for k, look in enumerate(entry['looks']):
            for cls in look['classes']:
                # An akimbo weapon's left hand is its own look ('left'); everything else by class.
                manifest['left' if look.get('hand') == 'left' else 'classes'][cls] = {'group': gid, 'look': k}
    for name, text in B.vmts.items():
        target = B.out / 'materials' / (name + '.vmt')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='ascii', errors='replace')
    manifest['issues'] = B.issues
    (B.out / ('manifest_%s.json' % part)).write_text(json.dumps(manifest, indent=1), encoding='utf-8')


# ==================================================================================================
# Entry
# ==================================================================================================

def main():
    argv = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else sys.argv[1:]
    if argv[:1] == ['worker']:
        # Jobs that need Blender. The tool itself runs on plain Python: a game started from inside
        # Blender draws its viewmodel black (measured), so Blender never starts the game.
        jobs = {'plan': lambda: worker_plan(argv[2]), 'bake': lambda: worker_bake(argv[2], argv[3]),
                'images': lambda: compare_shots(argv[2]), 'check': worker_check,
                'install-sourceio': lambda: worker_install_sourceio(argv[2])}
        jobs[argv[1]]()
        return 0
    if not argv or argv[0] == 'menu':
        menu()
        return 0
    try:
        run_command(argv)
    except KeyboardInterrupt:
        say('Stopped.')
        return 1
    except SystemExit as stop:
        if stop.code not in (None, 0):
            say(str(stop.code))
            return 1
    return 0


if __name__ == '__main__':
    code = 1
    try:
        code = main()
    except Exception:
        traceback.print_exc()
    sys.stdout.flush()
    # Straight out, without Blender's own exit message.
    os._exit(code or 0)
