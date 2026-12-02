-- SCK bake, the in-game half (see README.md). sck_bake.py copies this file into a test addon,
-- starts the game, and removes the addon again afterwards. It only does anything while
-- data/sck_bake/job.json exists:
--   dump  every weapon's final SCK tables (upgrade branches and quality tiers included), SCK's
--         draw order, how each prop is posed when drawn, and materials made at runtime
--   test  each weapon drawn with SCK, then baked, with the same screenshots; then optionally a
--         render-time test with bots holding the gun
--   entities  the props an entity's code builds (turrets, zappers, capture points), recorded over
--         a dozen frames
--   play  everything in the result drawn baked, with tools to look around (sck_bake.bat play)
-- The result folder of a bake is also an addon: installed, this file finds the result's manifest
-- (lua/sck_bake/manifest.lua) and draws every weapon that passed the test baked ("runtime" mode).
AddCSLuaFile()

local RUNTIME_MANIFEST = "sck_bake/manifest.lua"
local JOB = util.JSONToTable(file.Read("sck_bake/job.json", "DATA") or "", false, true)
if not JOB and file.Exists(RUNTIME_MANIFEST, "LUA") then
	if SERVER then
		AddCSLuaFile(RUNTIME_MANIFEST)
		return
	end
	JOB = {mode = "runtime"}
end
if not JOB then return end

-- Installed for players, it only speaks with developer 1.
local developer = GetConVar("developer")
local function say(...)
	if JOB.mode == "runtime" and developer:GetInt() < 1 then return end
	MsgN("[SCKBAKE] ", ...)
end

-- Your own gamemode's additions: sck_bake.local.lua next to the tool (kept out of git, like
-- sck_bake.local.ini) returns a table of functions, called below where a gamemode needs more than
-- the general steps (see README, "Your gamemode's own rules"). Without it, nothing extra runs.
local LOCAL_FILE = "sck_bake_local.lua"
local LOCAL = {}
if JOB.mode ~= "runtime" and file.Exists(LOCAL_FILE, "LUA") then
	if SERVER then AddCSLuaFile(LOCAL_FILE) end
	LOCAL = include(LOCAL_FILE) or {}
end
local function ext(name, ...)
	local f = LOCAL[name]
	if f then return f(...) end
end

-- A season's content (a summer-only entity, say) exists only while the game thinks it's that
-- season, which the server works out from the date while loading: the test game is told a date in it.
local SEASON_DATES = {halloween = {10, 15}, christmas = {12, 15}, valentines = {2, 10}, easter = {4, 15}, summer = {7, 15}}
if SERVER and JOB.season and SEASON_DATES[JOB.season] then
	local real_time = os.time
	local date = SEASON_DATES[JOB.season]
	os.time = function(t)
		if t ~= nil then return real_time(t) end
		return real_time({year = tonumber(os.date("%Y")), month = date[1], day = date[2], hour = 12})
	end
	hook.Add("Initialize", "sck_bake_season", function() os.time = real_time end)
end

-- The game is loaded (the tool's time for the job starts now).
if CLIENT then hook.Add("InitPostEntity", "sck_bake_ready", function() say("READY") end) end

-- The Workshop packs the server sends players (the gamemode's and its addons'), which a test game
-- doesn't download: mounted here unless the game has them.
for _, pack in ipairs(JOB.mounts or {}) do
	if file.Exists(pack.sample, "GAME") then continue end
	local ok, files = game.MountGMA(pack.path)
	say("MOUNT ", pack.id, " ", SERVER and "server " or "client ", tostring(ok), " (", istable(files) and #files or 0, " files)")
end

----------------------------------------------------------------------------------------------------
-- Dump (client)
----------------------------------------------------------------------------------------------------
-- Weapon class names anywhere in a table (shop signatures are looked up as items).
local function weapon_names(value, out, seen)
	out, seen = out or {}, seen or {}
	if isstring(value) then
		if value:sub(1, 7) == "weapon_" then out[value] = true
		elseif GAMEMODE and GAMEMODE.Items and istable(GAMEMODE.Items[value]) and isstring(GAMEMODE.Items[value].SWEP) then
			out[GAMEMODE.Items[value].SWEP] = true
		end
	elseif istable(value) and not seen[value] then
		seen[value] = true
		for k, v in pairs(value) do
			weapon_names(k, out, seen)
			weapon_names(v, out, seen)
		end
	end
	return out
end

if JOB.mode == "dump" and SERVER then
	-- What only the server knows about getting weapons (lists the gamemode keeps on the server only).
	hook.Add("InitPostEntity", "sck_bake", function()
		timer.Simple(2, function()
			local lists = ext("server_weapon_lists") or {}
			local names = {}
			for _, list in pairs(lists) do weapon_names(list, names) end
			file.CreateDir("sck_bake/dump")
			file.Write("sck_bake/dump/access_server.json", util.TableToJSON(table.GetKeys(names)))
		end)
	end)
	return
end

if JOB.mode == "dump" then

	-- Materials made in Lua, exactly as the code makes them. Read back from the engine they come out
	-- changed: colours converted to linear light, some values clamped, proxies gone. This file runs
	-- before the gamemode, so every CreateMaterial call is seen.
	local created = {}
	local create_material = CreateMaterial
	CreateMaterial = function(name, shader, params, ...)
		-- A name made twice keeps its first material (the engine returns the existing one).
		if isstring(name) and isstring(shader) and istable(params) and not created[name:lower()] then
			created[name:lower()] = {shader = shader, params = table.Copy(params)}
		end
		return create_material(name, shader, params, ...)
	end

	-- SCKInit + build_render_order in gamemode/sck/cl_sck.lua: the tables are copied, then models
	-- are drawn in reverse pairs() order, "highrender" ones last.
	local function draw_order(elements)
		if not elements then return nil end
		local copy = (table.FullCopy or table.Copy)(elements)
		local models = {}
		for name, el in pairs(copy) do
			if el.type == "Model" and not el.highrender then table.insert(models, 1, name) end
		end
		for name, el in pairs(copy) do
			if el.type == "Model" and el.highrender then models[#models + 1] = name end
		end
		return models
	end

	-- Vectors, angles and colours as lists; a function only as a mark that there is one (a part with
	-- code run while drawing, e.g. bbp bone callbacks, stays in SCK).
	local function plain(v)
		local t = type(v)
		if t == "Vector" then return {v.x, v.y, v.z}
		elseif t == "Angle" then return {v.p, v.y, v.r}
		elseif t == "table" then
			if IsColor(v) or (v.r and v.g and v.b and v.a and table.Count(v) == 4) then return {v.r, v.g, v.b, v.a} end
			local out = {}
			for k, x in pairs(v) do
				local c = plain(x)
				if c ~= nil then out[tostring(k)] = c end
			end
			return out
		elseif t == "number" or t == "string" or t == "boolean" then return v
		elseif t == "function" then return "<function>" end
	end

	local FLAGS = {[16] = "$vertexcolor", [32] = "$vertexalpha", [64] = "$selfillum", [128] = "$additive",
		[256] = "$alphatest", [2048] = "$model", [8192] = "$nocull", [16384] = "$nofog", [32768] = "$ignorez",
		[1048576] = "$basealphaenvmapmask", [2097152] = "$translucent", [4194304] = "$normalmapalphaenvmapmask",
		[134217728] = "$halflambert"}

	-- A CreateMaterial parameter as VMT text (nested tables such as Proxies stay tables).
	local function vmt_value(v)
		local t = type(v)
		if t == "string" then return v
		elseif t == "number" then return string.format("%.6g", v)
		elseif t == "boolean" then return v and "1" or "0"
		elseif t == "Vector" then return string.format("[%.6g %.6g %.6g]", v.x, v.y, v.z)
		elseif t == "ITexture" then return v:GetName()
		elseif t == "table" then
			local out = {}
			for k, x in pairs(v) do
				local c = vmt_value(x)
				if c ~= nil then out[tostring(k)] = c end
			end
			return out
		end
	end

	-- A material made with CreateMaterial in Lua: its shader and parameters, as the code gave them
	-- (else read back from the engine, for materials made some other way).
	local function runtime_material(name)
		local made = created[name:lower():gsub("^!", "")]
		if made then return {shader = made.shader, params = vmt_value(made.params), asMade = true} end
		local mat = Material(name)
		if not mat or mat:IsError() then return end
		local params = {}
		for key, value in pairs(mat:GetKeyValues()) do
			local t = type(value)
			if key == "$flags" then
				for bit_value, flag in pairs(FLAGS) do
					if bit.band(value, bit_value) ~= 0 then params[flag] = "1" end
				end
			elseif key:sub(1, 6) == "$flags" then
			elseif t == "ITexture" then
				if not value:IsError() then params[key] = value:GetName() end
			elseif t == "Vector" then
				params[key] = string.format("[%g %g %g]", value.x, value.y, value.z)
			elseif t == "number" then
				params[key] = string.format("%g", value)
			elseif t == "string" and value ~= "" then
				params[key] = value
			end
		end
		return {shader = mat:GetShader(), params = params}
	end

	-- How a prop's bones sit when SCK draws it, with the prop at the origin. Made the way
	-- CreateSCKModels makes it: a client prop, or a ClientsideModel for "flexmdl" parts (the two
	-- can pose a model differently, e.g. CS:S world-weapon models).
	local function drawn_pose(path, flex)
		util.PrecacheModel(path)
		local ent = flex and ClientsideModel(path, RENDERGROUP_OTHER) or ents.CreateClientProp()
		if not IsValid(ent) then return end
		if not flex then ent:SetModel(path) end
		ent:SetPos(vector_origin)
		ent:SetAngles(angle_zero)
		ent:SetNoDraw(true)
		if not flex then ent:Spawn() end
		ent:SetPos(vector_origin)
		ent:SetAngles(angle_zero)
		ent:SetupBones()
		local bones = {}
		for i = 0, ent:GetBoneCount() - 1 do
			local m = ent:GetBoneMatrix(i)
			if m then
				local t = m:ToTable()
				bones[ent:GetBoneName(i)] = {t[1][1], t[1][2], t[1][3], t[1][4], t[2][1], t[2][2], t[2][3], t[2][4],
					t[3][1], t[3][2], t[3][3], t[3][4]}
			end
		end
		ent:Remove()
		return bones
	end

	-- A weapon whose Initialize builds its SCK tables (an upgrade branch giving the weapon new parts):
	-- the tables it really has are the ones Initialize assigns. Run on a stand-in weapon (its own
	-- fields, the engine's methods doing nothing), only for an Initialize whose own lines assign them.
	local sources, engine_methods = {}, {}
	for _, name in ipairs({"Weapon", "Entity"}) do
		for k, v in pairs(FindMetaTable(name) or {}) do
			if isfunction(v) then engine_methods[k] = true end
		end
	end
	local function initialized_tables(w)
		local init = w.Initialize
		local info = isfunction(init) and debug.getinfo(init, "S")
		if not info or info.what ~= "Lua" or info.linedefined <= 0 then return w end
		-- The full path: short_src is cut to about 60 characters (gamemodes/.../a_long_weapon_name.lua).
		local src = info.source:sub(1, 1) == "@" and info.source:sub(2) or info.short_src
		if sources[src] == nil then sources[src] = string.Explode("\n", file.Read(src, "GAME") or "") end
		local body = table.concat(sources[src], "\n", info.linedefined, math.min(info.lastlinedefined, #sources[src]))
		if not body:find("[VW]Elements[LR]?%s*=[^=]") then return w end
		local nothing = function() end
		-- A field the weapon doesn't have reads as nil, as on a real weapon (a base that adds
		-- self.Tier or 1 to its weight); a method it calls that the stand-in lacks (SCKInit) does
		-- nothing from the next run on.
		local function run(own_methods)
			local stubs, stand_in, ok = {}
			for _ = 1, 16 do
				stand_in = setmetatable({}, {__index = function(_, k)
					local v = w[k]
					if v == nil then return (engine_methods[k] or stubs[k]) and nothing or nil end
					return (own_methods or not isfunction(v)) and v or nothing
				end})
				local err
				ok, err = pcall(init, stand_in)
				local missing = not ok and isstring(err) and err:match("attempt to call method '([%w_]+)' %(a nil value%)")
				if ok or not missing or stubs[missing] then break end
				stubs[missing] = true
			end
			return ok, stand_in
		end
		-- With the weapon's own methods first (some build the tables); if one of them errors on a
		-- stand-in before the tables are assigned, again with those methods doing nothing.
		-- A failed first try may have stopped halfway (a base copies the parts in SCKInit,
		-- then errors before the weapon empties them), so the retry's tables come first.
		local ok, stand_in = run(true)
		local tries = ok and {stand_in} or {select(2, run(false)), stand_in}
		local out = table.Copy(w)
		for _, key in ipairs({"VElements", "WElements", "VElementsL", "VElementsR"}) do
			for _, try in ipairs(tries) do
				local made = rawget(try, key)
				if made ~= nil then
					out[key] = made
					break
				end
			end
		end
		return out
	end

	local function dump()
		local orders, looks, by_key, models, materials = {}, {}, {}, {}, {}
		local function add_look(class, w, entity)
			local akimbo = istable(w and w.VElementsL) and next(w.VElementsL) and istable(w.VElementsR) and next(w.VElementsR)
			if w and (w.VElements or w.WElements or akimbo) then
				-- Akimbo weapons: SCK draws VElementsR on the right viewmodel and VElementsL on the left.
				orders[class] = {v = draw_order(w.VElements), w = draw_order(w.WElements),
					vr = akimbo and draw_order(w.VElementsR) or nil, vl = akimbo and draw_order(w.VElementsL) or nil}
				for _, tab in ipairs({w.VElements or {}, w.WElements or {}, akimbo and w.VElementsL or {}, akimbo and w.VElementsR or {}}) do
					for _, el in pairs(tab) do
						if el.type == "Model" then
							if isstring(el.model) and el.model ~= "" then
								models[el.model:lower()] = true
								if el.flexmdl then models[el.model:lower() .. "|flex"] = true end
							end
							if isstring(el.material) and el.material ~= "" then materials[el.material:lower()] = true end
						end
					end
				end
				-- Classes that look exactly the same share one entry (a "look").
				local recipe = {VElements = plain(w.VElements or {}), WElements = plain(w.WElements or {}),
					VElementsL = akimbo and plain(w.VElementsL) or nil, VElementsR = akimbo and plain(w.VElementsR) or nil,
					ViewModelFlipLeft = akimbo and (w.ViewModelFlipLeft or false) or nil,
					ViewModel = w.ViewModel, WorldModel = w.WorldModel, ViewModelFlip = w.ViewModelFlip or false,
					ShowViewModel = w.ShowViewModel ~= false, ShowWorldModel = w.ShowWorldModel ~= false,
					UseHands = w.UseHands and true or nil,
					ViewModelBoneMods = plain(w.ViewModelBoneMods or {}),
					-- Parts ZS's shared weapon code uses by name (inherited values included): ammo
					-- rounds it hides, parts lasers start at, the part a swing trail follows.
					BulletHide = plain(w.BulletHide), LaserAttachment = plain(w.LaserAttachment),
					SwingTrailParent = isstring(w.SwingTrailParent) and w.SwingTrailParent or nil,
					-- An entity drawing SCK on itself (a flesh craft): world parts only, on its own bones.
					Entity = entity or nil}
				local key = util.CRC(util.TableToJSON(recipe))
				local look = by_key[key]
				if not look then
					look = {classes = {}, recipe = recipe}
					by_key[key] = look
					looks[#looks + 1] = look
				end
				look.classes[#look.classes + 1] = class
			end
		end
		for _, swep in ipairs(weapons.GetList()) do
			local w = weapons.Get(swep.ClassName)
			add_look(swep.ClassName, w and initialized_tables(w))
		end
		-- Entities with SCK parts of their own. Most draw them as world parts (SCKWorldModel: flesh
		-- crafts); some the viewmodel way on their own model (SCKModel: thrown grenades), which only
		-- draws parts whose bone that model has. Their model is the world model, or the "viewmodel".
		-- Only entities whose draw code calls ZS's SCK (some carry a private copy of old SCK code, the
		-- gravity grenade's cl_animations.lua, which the baked draw can't take over).
		local function draw_code(e)
			local text = ""
			for _, fn in ipairs({e.Draw, e.DrawTranslucent}) do
				local info = isfunction(fn) and debug.getinfo(fn, "S")
				if info and info.what == "Lua" and info.linedefined > 0 and info.source:sub(1, 1) == "@" then
					local src = info.source:sub(2)
					if sources[src] == nil then sources[src] = string.Explode("\n", file.Read(src, "GAME") or "") end
					text = text .. table.concat(sources[src], "\n", info.linedefined, math.min(info.lastlinedefined, #sources[src]))
				end
			end
			return text
		end
		local skipped = {}
		for class in pairs(scripted_ents.GetList()) do
			local e = scripted_ents.Get(class)
			if e and istable(e.WElements) and next(e.WElements) then
				local code = draw_code(e)
				if code:find("SCKModel%(") then
					add_look(class, {VElements = e.WElements, ViewModel = e.Model, ShowViewModel = true}, true)
				elseif code:find("SCKWorldModel%(") or code:find("RenderModels%(") and isfunction(e.RenderModels) then
					-- (RenderModels: a private copy of classic SCK some projectiles carry, the same math.)
					add_look(class, {WElements = e.WElements, WorldModel = e.Model, ShowWorldModel = e.ShowWorldModel}, true)
				else
					skipped[#skipped + 1] = class
				end
			end
		end
		if #skipped > 0 then
			table.sort(skipped)
			say("NOTE entities with SCK tables their draw code doesn't draw with ZS's SCK (left as they are): ", table.concat(skipped, ", "))
		end

		-- What this game really has: SCK skips a part whose model file is missing, and a material
		-- override that doesn't exist leaves the prop's own materials. The bake follows this list
		-- rather than guessing which content the game mounts.
		local poses, mats, has = {}, {}, {models = {}, materials = {}}
		for key in pairs(models) do
			local path, flex = key:match("^(.-)(|flex)$")
			path = path or key
			has.models[path] = file.Exists(path, "GAME")
			if has.models[path] then poses[key] = drawn_pose(path, flex ~= nil) end
		end
		for name in pairs(materials) do
			-- "!" materials are made by weapon code, some only once the weapon is used: not knowable here.
			if name:sub(1, 1) ~= "!" then
				local mat = Material(name)
				has.materials[name] = mat ~= nil and not mat:IsError()
			end
			if not file.Exists("materials/" .. name .. ".vmt", "GAME") then mats[name] = runtime_material(name) end
		end
		-- Every other material made in Lua too, for skins that swap one in (skin_<name> settings).
		for name in pairs(created) do
			if not mats["!" .. name] and not mats[name] then mats["!" .. name] = runtime_material("!" .. name) end
		end

		-- How players get weapons, for "only accessible weapons" (sck_bake.py works the rule out):
		-- shop items, zombie classes, and what the gamemode's own rules add (sck_bake.local.lua):
		-- each weapon's upgrade branches and tier variants, weapons handed out some other way (extra).
		-- (shop: the gamemode has a shop list to go by; without one every weapon counts as reachable.)
		local access = {items = {}, branches = {}, variants = {}, zombies = {}, extra = {}, shop = istable(GAMEMODE.Items)}
		for _, it in ipairs(GAMEMODE.Items or {}) do
			if isstring(it.SWEP) and it.SWEP:sub(1, 7) == "weapon_" then
				access.items[#access.items + 1] = {swep = it.SWEP, hidden = it.Hidden or false}
			end
		end
		for _, c in ipairs(GAMEMODE.ZombieClasses or {}) do
			if isstring(c.SWEP) then
				access.zombies[#access.zombies + 1] = {swep = c.SWEP, disabled = c.Disabled or false, season = c.Season and true or false}
			end
		end
		ext("access", access)

		-- The models players' first-person hands can be (one per player model).
		has.hands = {}
		for name in pairs(player_manager.AllValidModels()) do
			local hands = player_manager.TranslatePlayerHands(name)
			if hands and isstring(hands.model) then has.hands[hands.model:lower()] = true end
		end

		file.CreateDir("sck_bake/dump")
		file.Write("sck_bake/dump/access.json", util.TableToJSON(access))
		file.Write("sck_bake/dump/render_order.json", util.TableToJSON(orders))
		file.Write("sck_bake/dump/poses.json", util.TableToJSON(poses))
		file.Write("sck_bake/dump/materials.json", util.TableToJSON(mats))
		file.Write("sck_bake/dump/looks.json", util.TableToJSON(looks))
		file.Write("sck_bake/dump/exists.json", util.TableToJSON(has))
		say("DUMP DONE looks ", #looks, " props ", table.Count(poses), " runtime materials ", table.Count(mats))
	end

	hook.Add("InitPostEntity", "sck_bake", function()
		timer.Simple(3, function()
			local ok, err = pcall(dump)
			if not ok then say("FAIL dump ", err) end
		end)
	end)
	return
end

----------------------------------------------------------------------------------------------------
-- Entities: the props an entity's code builds (no SCK table to read, so they're recorded in game)
----------------------------------------------------------------------------------------------------
if JOB.mode == "entities" and SERVER then
	-- One entity at a time, on the ground in front of the player; the client asks for the next one.
	util.AddNetworkString("sck_bake_entity")
	local queue, current
	local function next_entity(pl)
		if not queue then
			-- An entity that looks different per type (the gamemode's own rules list the types):
			-- one look each, id <class>.<type>. Built now, once the gamemode has registered them.
			queue = {}
			for _, class in ipairs(JOB.entities or {}) do
				local types = ext("entity_types", class, scripted_ents.GetStored(class))
				for _, t in ipairs(types or {}) do
					queue[#queue + 1] = {class = class, type = t.type, id = t.id}
				end
				if not types then queue[#queue + 1] = {class = class, id = class} end
			end
		end
		if IsValid(current) then current:Remove() end
		local spec = table.remove(queue, 1)
		if not spec then
			net.Start("sck_bake_entity")
			net.WriteString("")
			net.Send(pl)
			return
		end
		local tr = util.TraceLine({start = pl:EyePos(), endpos = pl:EyePos() + pl:GetForward() * 160, filter = pl})
		local ground = util.TraceLine({start = tr.HitPos - pl:GetForward() * 40, endpos = tr.HitPos - pl:GetForward() * 40 - Vector(0, 0, 400), filter = pl})
		ext("before_entity_spawn")
		current = ents.Create(spec.class)
		if IsValid(current) then
			current:SetPos(ground.HitPos)
			current:SetAngles(Angle(0, pl:EyeAngles().yaw + 180, 0))
			current:Spawn()
			if spec.type then ext("set_up_entity", current, spec.type) end
			if current.SetObjectOwner then current:SetObjectOwner(pl) end
		end
		-- (Started only now: the spawn setup may send messages of its own.)
		net.Start("sck_bake_entity")
		net.WriteString(spec.id)
		net.WriteInt(IsValid(current) and current:EntIndex() or -1, 16)
		net.Send(pl)
	end
	net.Receive("sck_bake_entity", function(_, pl) next_entity(pl) end)
	hook.Add("PlayerInitialSpawn", "sck_bake", function(pl)
		if pl:IsBot() then return end
		timer.Simple(5, function() if IsValid(pl) then next_entity(pl) end end)
	end)
	hook.Add("OnLuaError", "sck_bake", function(err) say("LUAERROR ", tostring(err)) end)
	return
end

if JOB.mode == "entities" then
	-- What Lua can't read back from a prop: its render matrix, and how the code draws it by hand
	-- (the colour, blend and material override active at its DrawModel call).
	local meta = FindMetaTable("Entity")
	local matrices, drawn, override = setmetatable({}, {__mode = "k"}), setmetatable({}, {__mode = "k"}), nil
	local enable_matrix, disable_matrix, draw_model = meta.EnableMatrix, meta.DisableMatrix, meta.DrawModel
	function meta:EnableMatrix(kind, m, ...)
		if kind == "RenderMultiply" then matrices[self] = m:ToTable() end
		return enable_matrix(self, kind, m, ...)
	end
	function meta:DisableMatrix(kind, ...)
		if kind == "RenderMultiply" then matrices[self] = nil end
		return disable_matrix(self, kind, ...)
	end
	-- (GetMaterial doesn't give back a material made in Lua, "!brown": the one the code set is kept.)
	local materials_set, set_material = setmetatable({}, {__mode = "k"}), meta.SetMaterial
	function meta:SetMaterial(mat, ...)
		materials_set[self] = isstring(mat) and mat or nil
		return set_material(self, mat, ...)
	end
	local model_override = render.ModelMaterialOverride
	function render.ModelMaterialOverride(mat, ...)
		override = mat and mat:GetName() or nil
		return model_override(mat, ...)
	end
	function meta:DrawModel(...)
		local r, g, b = render.GetColorModulation()
		drawn[self] = {color = {r, g, b}, blend = render.GetBlend(), override = override}
		return draw_model(self, ...)
	end
	-- Props the code places while running (a turret aims its gun every frame, even with nothing to
	-- aim at): they move in play, though a recording may catch them still.
	local placed = setmetatable({}, {__mode = "k"})
	for _, name in ipairs({"SetPos", "SetAngles", "SetLocalPos", "SetLocalAngles", "SetRenderOrigin", "SetRenderAngles"}) do
		local original = meta[name]
		meta[name] = function(self, ...)
			placed[self] = true
			return original(self, ...)
		end
	end

	-- A part's angle the way SCK reads one (cl_sck.lua: turned around up, then right, then forward,
	-- each in the turned frame), which isn't an engine angle once it pitches or rolls. Of the sign
	-- conventions, the one that puts the prop exactly as the code did, checked with SCK's own turn.
	local function sck_turn(ang, delta)
		if delta.y ~= 0 then local axis = Vector(0, 0, 1) axis:Rotate(ang) ang:RotateAroundAxis(axis, delta.y) end
		if delta.p ~= 0 then local axis = Vector(0, -1, 0) axis:Rotate(ang) ang:RotateAroundAxis(axis, delta.p) end
		if delta.r ~= 0 then local axis = Vector(1, 0, 0) axis:Rotate(ang) ang:RotateAroundAxis(axis, delta.r) end
	end
	local function sck_angle(base, target, l)
		local best, err
		for _, c in ipairs({Angle(l.p, l.y, l.r), Angle(-l.p, l.y, l.r), Angle(l.p, l.y, -l.r), Angle(-l.p, l.y, -l.r)}) do
			local a = Angle(base.p, base.y, base.r)
			sck_turn(a, c)
			local e = (a:Forward() - target:Forward()):Length() + (a:Up() - target:Up()):Length()
			if not err or e < err then best, err = c, e end
		end
		return {best.p, best.y, best.r}, err
	end

	-- The entity's props: clientside entities its table holds (named fields and lists, like Parts).
	local function props_of(ent)
		local out = {}
		local function scan(t, prefix, depth)
			for k, v in pairs(t) do
				local name = prefix .. tostring(k)
				if isentity(v) and IsValid(v) and v ~= ent and v:EntIndex() == -1 then
					out[name] = v
				elseif istable(v) and depth > 0 and not isentity(v) then
					scan(v, name .. ".", depth - 1)
				end
			end
		end
		scan(ent:GetTable(), "", 1)
		return out
	end

	local function state(ent, origin)
		local mats = {}
		for i = 0, #(ent:GetMaterials() or {}) - 1 do
			local sub = ent:GetSubMaterial(i)
			if sub ~= "" then mats[tostring(i)] = sub end
		end
		local groups = {}
		for _, bg in ipairs(ent:GetBodyGroups() or {}) do
			if ent:GetBodygroup(bg.id) ~= 0 then groups[tostring(bg.id)] = ent:GetBodygroup(bg.id) end
		end
		local col = ent:GetColor()
		local out = {model = ent:GetModel(), skin = ent:GetSkin(), material = materials_set[ent] or ent:GetMaterial(), submaterials = mats,
			bodygroups = groups, color = {col.r, col.g, col.b, col.a}, matrix = matrices[ent], scale = ent:GetModelScale(),
			noDraw = ent:GetNoDraw(), renderMode = ent:GetRenderMode(), drawnByCode = drawn[ent], placedByCode = placed[ent]}
		if origin then
			-- Relative to the entity's root bone (where a baked part would hang, the way SCK hangs one).
			local m = origin:GetBoneCount() > 0 and origin:GetBoneMatrix(0)
			local opos, oang = m and m:GetTranslation() or origin:GetPos(), m and m:GetAngles() or origin:GetAngles()
			local pos, ang = WorldToLocal(ent:GetPos(), ent:GetAngles(), opos, oang)
			out.pos = {pos.x, pos.y, pos.z}
			out.ang, out.angleError = sck_angle(oang, ent:GetAngles(), ang)
			-- The animation it's posed in (a prop the code plays a sequence on moves if its cycle does).
			out.sequence, out.cycle = ent:GetSequence(), math.Round(ent:GetCycle(), 4)
			local params = {}
			for i = 0, ent:GetNumPoseParameters() - 1 do params[ent:GetPoseParameterName(i)] = math.Round(ent:GetPoseParameter(i), 4) end
			out.poseParameters = params
		end
		return out
	end
	-- How the prop's bones sit, relative to the prop (the same form the game read measures for SCK's
	-- props): the pose its code gave it, or its model's own (an effect model's isn't its bind pose).
	-- Its model scale is taken out: the bake scales the part itself.
	local function bones_of(ent)
		local frame = Matrix()
		frame:SetTranslation(ent:GetPos())
		frame:SetAngles(ent:GetAngles())
		frame:Invert()
		local s = ent:GetModelScale()
		if s and s > 0 and s ~= 1 then
			local unscale = Matrix()
			unscale:Scale(Vector(1 / s, 1 / s, 1 / s))
			frame = unscale * frame
		end
		local bones = {}
		ent:SetupBones()
		for i = 0, ent:GetBoneCount() - 1 do
			local m = ent:GetBoneMatrix(i)
			if m then
				local t = (frame * m):ToTable()
				bones[ent:GetBoneName(i)] = {t[1][1], t[1][2], t[1][3], t[1][4], t[2][1], t[2][2], t[2][3], t[2][4],
					t[3][1], t[3][2], t[3][3], t[3][4]}
			end
		end
		return bones
	end

	local target, view
	hook.Add("CalcView", "sck_bake", function(pl, pos, ang, fov)
		if not IsValid(target) then return end
		local center = target:WorldSpaceCenter()
		local eye = center + target:GetForward() * view + Vector(0, 0, view * 0.4)
		return {origin = eye, angles = (center - eye):Angle(), fov = 70, drawviewer = false}
	end)

	net.Receive("sck_bake_entity", function()
		local id = net.ReadString()
		if id == "" then
			say("ENTITIES DONE")
			return
		end
		local index = net.ReadInt(16)
		local frames, samples = {}, 0
		target = nil
		-- Wait for it to reach the client, let it set itself up (props made on the first draw), then
		-- record a dozen frames.
		timer.Create("sck_bake_entity", 0.15, 0, function()
			samples = samples + 1
			if not IsValid(target) then
				target = index > 0 and Entity(index) or nil
				if not IsValid(target) then
					if samples < 40 then return end
					timer.Remove("sck_bake_entity")
					say("ENTITY FAIL ", id, " (didn't spawn)")
					net.Start("sck_bake_entity") net.SendToServer()
					return
				end
				view = math.max(60, target:BoundingRadius() * 2.5)
				samples = 0
			end
			if samples <= 15 then
				if samples == 15 then table.Empty(drawn) table.Empty(placed) end
				return
			end
			local frame = {entity = state(target), props = {}}
			for name, p in pairs(props_of(target)) do frame.props[name] = state(p, target) end
			table.Empty(drawn)
			table.Empty(placed)
			frames[#frames + 1] = frame
			if #frames < 12 then return end
			for name, p in pairs(props_of(target)) do
				if frame.props[name] then frame.props[name].bones = bones_of(p) end
			end
			timer.Remove("sck_bake_entity")
			file.CreateDir("sck_bake/entities")
			file.Write("sck_bake/entities/" .. id .. ".json", util.TableToJSON({id = id, class = target:GetClass(), frames = frames,
				model = target:GetModel(), rootBone = target:GetBoneCount() > 0 and target:GetBoneName(0) or nil,
				type = ext("recorded_type", target)}))
			say("ENTITY ", id, " props ", table.Count(frames[#frames].props))
			net.Start("sck_bake_entity") net.SendToServer()
		end)
	end)
	return
end

if JOB.mode ~= "test" and JOB.mode ~= "play" and JOB.mode ~= "runtime" then return end

----------------------------------------------------------------------------------------------------
-- Test: what to test (shared)
----------------------------------------------------------------------------------------------------
-- data/sck_bake/manifest.json (from the bake): class -> model group and look.
-- Installed (runtime): the manifest the result's lua folder carries, as a JSON string.
local MANIFEST = util.JSONToTable(JOB.mode == "runtime" and include(RUNTIME_MANIFEST) or file.Read("sck_bake/manifest.json", "DATA") or "{}",
	false, true) or {}
local WEAPONS, BY_CLASS, BY_TAG = {}, {}, {}
-- One baked look of a class: its model pieces, skin, and what SCK still draws.
local function baked_look(class, tag, group, look)
	local w = {class = class, tag = tag or class, pieces = group.pieces or {}, skin = look.skin or 0,
		keep = {v = look.view, w = look.world}, keepSet = {v = {}, w = {}},
		check = {v = look.view.check or {}, w = look.world.check or {}},
		parts = {v = look.view.parts or {}, w = look.world.parts or {}},
		covers = look.covers or {},
		anyMoving = #(look.view.moving or {}) > 0 or #(look.world.moving or {}) > 0, propTable = look.propTable}
	for _, name in ipairs(look.view.keep or {}) do w.keepSet.v[name] = true end
	for _, name in ipairs(look.world.keep or {}) do w.keepSet.w[name] = true end
	local present, passes_v, passes_w = #w.pieces > 0, 0, 0
	for _, piece in ipairs(w.pieces) do
		present = present and file.Exists(piece.model, "GAME")
		passes_v, passes_w = passes_v + #piece.passes.v, passes_w + #piece.passes.w
	end
	w.hasV = present and look.view.baked and passes_v > 0
	w.hasW = present and look.world.baked and passes_w > 0
	return w
end
-- look_index: an extra skin of the class's model (skin_<name> settings) instead of its own look.
local function add_weapon(class, tag, look_index)
	local map = MANIFEST.classes and MANIFEST.classes[class]
	if not map or (BY_CLASS[class] and not look_index) then return BY_CLASS[class] end
	local group = MANIFEST.groups[map.group]
	local look = group.looks[(look_index or map.look) + 1]
	if not look then return end
	local w = baked_look(class, tag, group, look)
	-- An akimbo weapon's left hand: its own look, drawn on the left viewmodel.
	local left = MANIFEST.left and MANIFEST.left[class]
	if left and not look_index then
		local lgroup = MANIFEST.groups[left.group]
		local llook = lgroup and lgroup.looks[left.look + 1]
		if llook then w.left = baked_look(class, w.tag .. "_left", lgroup, llook) end
	end
	w.anyMoving = w.anyMoving or (w.left and w.left.anyMoving) or false
	if look_index then
		w.swaps = look.swaps
	else
		BY_CLASS[class] = w
	end
	BY_TAG[w.tag] = w
	return w
end
for _, entry in ipairs(JOB.looks or {}) do
	local w = add_weapon(entry.class, entry.tag, entry.swaps and entry.look)
	if w then
		w.keys = entry.keys
		WEAPONS[#WEAPONS + 1] = w
	end
end
local PERF = JOB.perf
if PERF then add_weapon(PERF.class, PERF.class) end

-- A part by the name the bake has for it. Weapon code that adds parts with table.Add gets them
-- numbered (1, 2, 3...), and the weapons read through JSON turn the
-- numbers into strings. Sets of names from the bake are looked up with tostring(name) likewise.
local function part(elements, name)
	local el = elements[name]
	if el == nil and isstring(name) then
		local n = tonumber(name)
		if n then el = elements[n] end
	end
	return el
end

-- The SCK table a baked weapon keeps: every part stays (weapon code reads and moves parts by name,
-- and the bones of moving parts follow them), but the baked ones are hidden with no model, so SCK
-- only draws the parts left to it.
local function left_over(elements, info)
	if not elements or not info or not info.baked then return elements end
	local keep = {}
	for _, name in ipairs(info.keep or {}) do keep[name] = true end
	local out = {}
	for name, el in pairs(elements) do
		if keep[tostring(name)] or el.type ~= "Model" then
			out[name] = el
		else
			local anchor = table.Copy(el)
			anchor.model, anchor.hide, anchor.SCKBakeHide = "", true, true
			out[name] = anchor
		end
	end
	return out
end

----------------------------------------------------------------------------------------------------
-- Test: server, the script of the run
----------------------------------------------------------------------------------------------------
if SERVER then
	util.AddNetworkString("sck_bake")
	local function tell(kind, a, b)
		net.Start("sck_bake") net.WriteString(kind) net.WriteString(a or "") net.WriteString(b or "") net.Broadcast()
	end
	local function mode(class, m) BroadcastLua(string.format("SCKBAKE_Apply(%q,%q)", class, m)) end
	-- With ammo for it: a consumable without any takes itself away, and the player would hold
	-- nothing for the shots.
	-- A gamemode may let a zombie hold only its class's weapon and a human no zombie-only one; its
	-- own rules (sck_bake.local.lua) can hand any over.
	local function force_give(pl, class)
		local wep = ext("give", pl, class)
		if wep == nil then wep = pl:Give(class) end
		return wep
	end

	local function give(pl, class)
		pl:StripWeapons()
		local wep = force_give(pl, class)
		if IsValid(wep) and wep.GetPrimaryAmmoType and wep:GetPrimaryAmmoType() >= 0 then
			pl:GiveAmmo(math.max(wep.Primary and wep.Primary.ClipSize or 1, 1) * 3, wep:GetPrimaryAmmoType(), true)
		end
		pl:SelectWeapon(class)
	end

	local steps, host, testing = {}, nil, nil
	local function at(t, fn) steps[#steps + 1] = {t, fn} end

	-- The weapon being shot stays in the player's hands: some take themselves away when the player
	-- lacks something only a real game gives (a consumable without the skill that grants it).
	local strip = FindMetaTable("Player").StripWeapon
	FindMetaTable("Player").StripWeapon = function(pl, class, ...)
		if testing and pl == host and class == testing then return end
		return strip(pl, class, ...)
	end
	local spots, move_host, spot_index

	-- A zombie class's claws carry its SCK parts: the test plays that class (the first one whose
	-- weapon it is, an enabled one if there is), spawned the way ZS spawns a demiboss.
	-- (A quality tier or branch of a zombie weapon, weapon_zs_claws_q1, belongs to the class
	-- of its base weapon: a human can't hold it.) Only zombie-only weapons: a gun a zombie class also
	-- carries is tested the way players hold it.
	local function zombie_class(class)
		if not (weapons.Get(class) or {}).ZombieOnly then return end
		local found
		local base = class:gsub("_[qrstv]%d+$", "")
		for _, name in ipairs({class, base}) do
			for _, c in ipairs(GAMEMODE.ZombieClasses or {}) do
				if c.SWEP == name and (not found or found.Disabled and not c.Disabled) then found = c end
			end
			if found then break end
		end
		return found and found.Index
	end
	local function become_zombie(pl, index, class)
		pl:KillSilent()
		pl:SetTeam(TEAM_UNDEAD)
		pl:SetZombieClass(index)
		if pl.DoHulls then pl:DoHulls(index, TEAM_UNDEAD) end
		pl:UnSpectateAndSpawn()
		pl:GodEnable()
		if move_host and spot_index then move_host(spot_index) end
		-- A class the gamemode won't spawn as (hidden ones) leaves the player without
		-- its weapon: the weapon is handed over directly, since its SCK is what the test is about.
		timer.Simple(0.2, function()
			if IsValid(pl) and class and not (IsValid(pl:GetActiveWeapon()) and pl:GetActiveWeapon():GetClass() == class) then
				pl:StripWeapons()
				force_give(pl, class)
				pl:SelectWeapon(class)
			end
		end)
	end

	-- The run's schedule, made once the gamemode is loaded (zombie classes are looked up).
	local function build_steps()
		-- Round rules the test has to switch off (sck_bake.local.lua).
		ext("test_setup")
		-- Each screenshot is taken twice in the same frame, once with SCK and once baked (see the
		-- client), so time, animation and ammo are identical: whatever differs is the bake. Human
		-- weapons first, then zombie classes.
		-- Entities last: one may need the player to be a zombie (one a zombie class summons).
		local order = {}
		local function entity_look(w)
			local c = w.class:match("^[^.]+")
			return scripted_ents.GetStored(c) and not weapons.GetStored(c)
		end
		for _, w in ipairs(WEAPONS) do if not entity_look(w) and not zombie_class(w.class) then order[#order + 1] = w end end
		for _, w in ipairs(WEAPONS) do if not entity_look(w) and zombie_class(w.class) then order[#order + 1] = w end end
		for _, w in ipairs(WEAPONS) do if entity_look(w) then order[#order + 1] = w end end
		local t = 0
		for i, w in ipairs(order) do
			-- An entity with SCK of its own (a flesh craft): set down built in front of the player,
			-- shot from two sides by a camera on it.
			-- A recorded look's id is the class and the capture point type: <class>.<type>.
			local ent_class, ent_type = w.class:match("^([^.]+)%.?(.*)$")
			if scripted_ents.GetStored(ent_class) and not weapons.GetStored(ent_class) then
				local ent
				local function spawn_entity()
					local fwd = Angle(0, host:EyeAngles().yaw, 0):Forward()
					local ground = util.TraceLine({start = host:GetPos() + fwd * 140 + Vector(0, 0, 40),
						endpos = host:GetPos() + fwd * 140 - Vector(0, 0, 200), filter = host})
					ext("before_entity_spawn")
					ent = ents.Create(ent_class)
					if not IsValid(ent) then say("MISSING ", w.class) return end
					ent:SetPos(ground.HitPos + Vector(0, 0, 4))
					ent:SetAngles(Angle(0, host:EyeAngles().yaw + 180, 0))
					-- A thrown thing has its thrower as owner, as in game (SCK draws a grenade only then).
					if w.class:sub(1, 11) == "projectile_" then ent:SetOwner(host) end
					-- Its owner before it spawns, as a deploy gives it (some remove themselves without one).
					if ent.SetObjectOwner then ent:SetObjectOwner(host) end
					ent:Spawn()
					-- A typed one is set up the way the gamemode does it (sck_bake.local.lua).
					if ent_type ~= "" then ext("set_up_entity", ent, ent_type) end
					-- Held still and kept from going off while it's shot.
					local phys = ent:GetPhysicsObject()
					if IsValid(phys) then phys:EnableMotion(false) end
					if ent.DieTime then ent.DieTime = CurTime() + 3600 end
					if ent.SetObjectOwner then ent:SetObjectOwner(host) end
					if ent.SetBuilt then ent:SetBuilt(true) end
					-- Full health (only with a maximum set: health 0 destroys some deployables).
					if ent.GetMaxObjectHealth and ent.SetObjectHealth and ent:GetMaxObjectHealth() > 0 then
						ent:SetObjectHealth(ent:GetMaxObjectHealth())
					end
				end
				at(t, function()
					say("LOOK ", i, "/", #order, " ", w.class, " (entity)")
					testing = nil
					host:StripWeapons()
					spawn_entity()
				end)
				-- One that removes itself at once may want a zombie for its owner (a summoned one can
				-- destroy itself without one): again with the player a zombie (entities come last).
				at(t + 1, function()
					if IsValid(ent) or not host:IsValid() then return end
					local index
					for _, c in ipairs(GAMEMODE.ZombieClasses or {}) do
						index = index or (not c.Disabled and c.SWEP and c.Index) or nil
					end
					if index and host:Team() ~= TEAM_UNDEAD then
						become_zombie(host, index)
						timer.Simple(0.5, spawn_entity)
					end
				end)
				at(t + 2.5, function()
					if IsValid(ent) then
						tell("entity", tostring(ent:EntIndex()), w.class)
					else
						say("GONE ", w.class, ": the entity removed itself right after spawning")
					end
				end)
				at(t + 4, function() tell("shot", w.tag .. ".third", w.class) end)
				at(t + 5, function() tell("shot", w.tag .. ".front", w.class) end)
				at(t + 6, function() if IsValid(ent) then ent:Remove() end end)
				t = t + 7
				continue
			end
			local zombie = zombie_class(w.class)
			local melee = zombie or (weapons.Get(w.class) or {}).IsMelee
			local action, stop = melee and "+attack" or "+reload", melee and "-attack" or "-reload"
			local times = melee and {0.12, 0.25, 0.45} or {0.6, 1.2, 2.0}
			local function shot(name) tell("shot", w.tag .. "." .. name, w.class) end
			at(t, function()
				say("LOOK ", i, "/", #order, " ", w.class, zombie and " (zombie class)" or "")
				-- The game's weapons changed after they were read (an edit since): it has no such weapon.
				if not weapons.GetStored(w.class) then say("MISSING ", w.class) end
				testing = w.class
				mode(w.class, "sck")
			end)
			at(t + 0.5, function()
				if zombie then become_zombie(host, zombie, w.class) else give(host, w.class) end
			end)
			-- Now and then the player doesn't come back as the class (about one boss per long run: no
			-- weapon, then a human's fists): checked before the shots, and made that class once more.
			at(t + 2.5, function()
				local wep = host:GetActiveWeapon()
				if IsValid(wep) and wep:GetClass() == w.class then return end
				say("AGAIN ", w.class, ": the player holds ", IsValid(wep) and wep:GetClass() or "nothing",
					" (", team.GetName(host:Team()), host:Alive() and "" or ", dead", "), handing it over again")
				if zombie then become_zombie(host, zombie, w.class) else give(host, w.class) end
			end)
			if w.swaps then
				-- An extra skin: SCK draws the weapon with the same materials swapped (it applies a part's
				-- material within half a second).
				at(t + 1, function() tell("skin", w.tag) end)
			elseif w.anyMoving then
				-- Parts weapon code moves: shots while the draw animation runs.
				for k, dt in ipairs({0.1, 0.3, 0.55}) do
					at(t + 0.5 + dt, function() shot("draw" .. k) end)
				end
			end
			at(t + 4, function() shot("idle") end)
			at(t + 5, function() shot("third") end)
			at(t + 6, function()
				local wep = host:GetActiveWeapon()
				if IsValid(wep) and wep:GetMaxClip1() > 0 then
					wep:SetClip1(1)
					host:SetAmmo(30, wep:GetPrimaryAmmoType())
				end
			end)
			at(t + 6.5, function() host:ConCommand(action) end)
			at(t + 6.6, function() host:ConCommand(stop) end)
			for k, dt in ipairs(times) do
				at(t + 6.5 + dt, function() shot("act" .. k) end)
			end
			local span = 10
			-- test_keys in the settings: keys held for a moment (e.g. "+speed +reload" switches a weapon's
			-- form), then shots during and after what they start.
			if w.keys then
				local keys = string.Explode("%s+", w.keys, true)
				at(t + 9, function()
					for _, k in ipairs(keys) do if k ~= "" then host:ConCommand(k) end end
				end)
				at(t + 9.15, function()
					for _, k in ipairs(keys) do if k:sub(1, 1) == "+" then host:ConCommand("-" .. k:sub(2)) end end
				end)
				for k, dt in ipairs({0.15, 0.3, 0.5}) do
					at(t + 9 + dt, function() shot("key" .. k) end)
				end
				at(t + 11.5, function() shot("keyed") end)
				span = 13
			end
			t = t + span
		end

		-- Render time: bots holding the gun in front of the camera, with SCK, baked and no gun.
		if PERF then
			local bots, layout = {}, nil
			local count = PERF.bots or 20
			at(t, function()
				for i = 1, count do
					local bot = player.CreateNextBot("sckbot" .. i)
					if IsValid(bot) then bots[#bots + 1] = bot end
				end
			end)
			local function slots(origin, yaw)
				local ang = Angle(0, yaw, 0)
				local out = {}
				for i = 1, count do
					local row, col = math.floor((i - 1) / 5), (i - 1) % 5
					out[i] = origin + ang:Forward() * (100 + row * 40) + ang:Right() * ((col - 2) * 34)
				end
				return out
			end
			-- Every bot on open floor, in plain sight of the camera.
			local function clear(origin, yaw)
				local eye = origin + Vector(0, 0, 64)
				for _, pos in ipairs(slots(origin, yaw)) do
					local down = util.TraceLine({start = pos + Vector(0, 0, 40), endpos = pos - Vector(0, 0, 40), mask = MASK_PLAYERSOLID_BRUSHONLY})
					if not down.Hit or down.StartSolid then return false end
					local feet = down.HitPos + Vector(0, 0, 2)
					local room = util.TraceHull({start = feet, endpos = feet, mins = Vector(-16, -16, 0), maxs = Vector(16, 16, 72), mask = MASK_PLAYERSOLID_BRUSHONLY})
					if room.StartSolid or room.Hit then return false end
					if util.TraceLine({start = eye, endpos = feet + Vector(0, 0, 50), mask = MASK_SOLID_BRUSHONLY}).Hit then return false end
				end
				return true
			end
			local function find_layout()
				local spots = {host:GetPos()}
				for _, class in ipairs({"info_player_human", "info_player_counterterrorist", "info_player_start", "info_player_deathmatch",
					"info_player_combine", "info_player_rebel", "gmod_player_start"}) do
					for _, e in ipairs(ents.FindByClass(class)) do spots[#spots + 1] = e:GetPos() end
				end
				for _, origin in ipairs(spots) do
					for yaw = 0, 345, 15 do
						if clear(origin, yaw) then return {origin = origin, yaw = yaw} end
					end
				end
			end
			local function place()
				layout = layout or find_layout()
				if not layout then say("FAIL no open spot for the bots on this map") return end
				-- Only our bots, nobody dies, a stock player model.
				for _, p in ipairs(player.GetBots()) do
					if not table.HasValue(bots, p) then p:Kick("sck_bake") end
				end
				-- (TEAM_HUMAN: Zombie Survival's team; other gamemodes just respawn the player.)
				if not host:Alive() or TEAM_HUMAN and host:Team() ~= TEAM_HUMAN then
					if TEAM_HUMAN then host:SetTeam(TEAM_HUMAN) end
					host:Spawn()
				end
				host:GodEnable()
				host:SetPos(layout.origin)
				host:SetEyeAngles(Angle(0, layout.yaw, 0))
				host:SetMoveType(MOVETYPE_NONE)
				local positions = slots(layout.origin, layout.yaw)
				for i, bot in ipairs(bots) do
					if IsValid(bot) then
						if not bot:Alive() or TEAM_HUMAN and bot:Team() ~= TEAM_HUMAN then
							bot.NeverAlive = false
							if TEAM_HUMAN then bot:SetTeam(TEAM_HUMAN) end
							bot:Spawn()
						end
						bot:SetModel("models/player/kleiner.mdl")
						bot:GodEnable()
						bot:SetPos(positions[i])
						bot:SetEyeAngles(Angle(0, layout.yaw + 180, 0))
						bot:SetMoveType(MOVETYPE_NONE)
						bot:Freeze(true)
					end
				end
			end
			for round, m in ipairs({"none", "sck", "baked", "sck", "baked", "none"}) do
				at(t + 2, function()
					mode(PERF.class, m == "none" and "sck" or m)
					-- No gun drawn at all for "none"; otherwise other players' guns drawn at any distance.
					tell("radius", m == "none" and "0" or "500")
				end)
				at(t + 2.5, function()
					place()
					for _, bot in ipairs(bots) do if IsValid(bot) and bot:Alive() then give(bot, PERF.class) end end
					-- The player holds something plain (ZS's fists where the gamemode has them).
					if weapons.GetStored("weapon_zs_fists") then give(host, "weapon_zs_fists") else host:StripWeapons() end
				end)
				at(t + 5, function() place() tell("shot", "bots." .. round .. "." .. m) end)
				at(t + 6, function() tell("perf", m, "6") end)
				t = t + 13
			end
		end
		at(t + 2, function() testing = nil tell("restore") end)
		at(t + 3, function() say("DONE") end)
	end

	-- A well-lit open spot for the screenshots on any map: the client measures the light at every
	-- spawn point and walkable area, and the player stands in the brightest one.
	local function candidate_spots()
		local out = {}
		for _, class in ipairs({"info_player_human", "info_player_counterterrorist", "info_player_terrorist", "info_player_start",
			"info_player_deathmatch", "info_player_combine", "info_player_rebel", "gmod_player_start", "info_player_zombie"}) do
			for _, e in ipairs(ents.FindByClass(class)) do out[#out + 1] = e:GetPos() end
		end
		local areas = navmesh and navmesh.GetAllNavAreas and navmesh.GetAllNavAreas() or {}
		local step = math.max(1, math.floor(#areas / 400))
		for i = 1, #areas, step do
			if areas[i]:GetSizeX() >= 64 and areas[i]:GetSizeY() >= 64 then out[#out + 1] = areas[i]:GetCenter() end
		end
		local open = {}
		for _, pos in ipairs(out) do
			local feet = pos + Vector(0, 0, 4)
			local room = util.TraceHull({start = feet, endpos = feet, mins = Vector(-24, -24, 0), maxs = Vector(24, 24, 80), mask = MASK_PLAYERSOLID})
			if not room.StartSolid and not room.Hit then open[#open + 1] = {pos.x, pos.y, pos.z} end
		end
		return open
	end
	function move_host(index)
		spot_index = index
		local spot = spots and spots[index]
		if not spot or not IsValid(host) then return end
		local pos = Vector(spot[1], spot[2], spot[3] + 4)
		-- Face the most open direction, so the background is room rather than a wall.
		local best, yaw = -1, 0
		for y = 0, 315, 45 do
			local tr = util.TraceLine({start = pos + Vector(0, 0, 64), endpos = pos + Vector(0, 0, 64) + Angle(0, y, 0):Forward() * 2000, mask = MASK_SOLID_BRUSHONLY})
			if tr.Fraction > best then best, yaw = tr.Fraction, y end
		end
		host:SetPos(pos)
		host:SetEyeAngles(Angle(0, yaw, 0))
		host:SetVelocity(-host:GetVelocity())
		say("SPOT ", tostring(pos), " facing ", yaw)
	end
	net.Receive("sck_bake", function(_, pl)
		if pl ~= host then return end
		local kind, a = net.ReadString(), net.ReadString()
		if kind == "light" then move_host(tonumber(a)) end
	end)

	-- On Zombie Survival, wave 1 is started with the gamemode's own functions: one bot becomes the
	-- zombie, the wave starts and won't end. (Before the wave, ZS draws the viewmodel unlit.) Other
	-- gamemodes have no waves and skip this.
	local function start_wave()
		if not GAMEMODE.SetWaveStart or (GAMEMODE.GetWave and GAMEMODE:GetWave() > 0) then return end
		local zombie = player.CreateNextBot("sckzombie")
		-- A human who never dies and isn't seen: while the player plays a zombie class no human would
		-- be left, ZS would end the round and, past its time limit, change the map mid-test.
		local guard = player.CreateNextBot("sckhuman")
		timer.Simple(4, function()
			if not IsValid(guard) then return end
			guard:StripWeapons()
			guard:GodEnable()
			guard:SetNoDraw(true)
			guard:SetNotSolid(true)
			guard:DrawShadow(false)
			guard:Freeze(true)
		end)
		timer.Simple(0.5, function()
			if IsValid(zombie) then zombie:Kill() end
			gamemode.Call("SetWaveStart", CurTime())
		end)
		-- The gamemode's own rules for a test round (sck_bake.local.lua), e.g. no round end when
		-- zombies outnumber humans: a round restart would turn the player human mid-look.
		ext("wave_started")
		timer.Simple(2.5, function()
			gamemode.Call("SetWaveEnd", CurTime() + 99999)
			if IsValid(host) and host:Team() ~= TEAM_HUMAN and host.Redeem then host:Redeem() end
			if IsValid(host) then host:GodEnable() end
		end)
	end

	-- The player to the test's spot: the one in the settings, else the brightest open one (the
	-- client measures the light and answers with "light").
	local function go_to_spot()
		if JOB.spot then
			spots = {JOB.spot}
			return move_host(1)
		end
		spots = candidate_spots()
		if #spots == 0 then return end
		net.Start("sck_bake") net.WriteString("light") net.WriteString(util.TableToJSON(spots)) net.WriteString("") net.Send(host)
	end

	-- The most open of the map's spots: the most room in its narrower half of eight directions (a
	-- hall's middle beats a corridor), for looking at things from all around.
	local function open_spot()
		local best, score = nil, -1
		for _, p in ipairs(candidate_spots()) do
			local eye = Vector(p[1], p[2], p[3] + 40)
			local room = {}
			for y = 0, 315, 45 do
				local tr = util.TraceLine({start = eye, endpos = eye + Angle(0, y, 0):Forward() * 1000, mask = MASK_PLAYERSOLID})
				room[#room + 1] = tr.Fraction
			end
			table.sort(room)
			if room[4] > score then best, score = p, room[4] end
		end
		return best
	end

	if JOB.mode == "play" then
		-- A game to look around in with everything baked: wave 1 as in the test, in the map's most
		-- open spot (or the settings' spot), no schedule, and console commands to hold any gun, play
		-- any zombie class or set down any entity.
		hook.Add("PlayerInitialSpawn", "sck_bake", function(pl)
			if pl:IsBot() or host then return end
			host = pl
			timer.Simple(3, start_wave)
			timer.Simple(8, function()
				spots = {JOB.spot or open_spot()}
				move_host(1)
			end)
		end)
		concommand.Add("bake_give", function(pl, _, args)
			if not IsValid(pl) or not args[1] then return end
			if pl:Team() ~= TEAM_HUMAN and pl.Redeem then pl:Redeem() end
			give(pl, args[1])
		end)
		-- By name ("The Fast Zombie" or just "Fast Zombie") or by its weapon class.
		local function plain_name(name) return (string.lower(name or ""):gsub("^the ", "")) end
		local function find_zombie(name)
			local want = plain_name(name)
			for _, c in ipairs(GAMEMODE.ZombieClasses or {}) do
				if plain_name(c.Name) == want or (c.SWEP or "") == name then return c end
			end
		end
		concommand.Add("bake_zombie", function(pl, _, args)
			if not IsValid(pl) or not args[1] then return end
			local c = find_zombie(args[1])
			if not c then pl:ChatPrint("No zombie class " .. args[1]) return end
			become_zombie(pl, c.Index, c.SWEP)
		end)
		concommand.Add("bake_entity", function(pl, _, args)
			if not IsValid(pl) or not args[1] then return end
			local class, kind = args[1]:match("^([^.]+)%.?(.*)$")
			local tr = pl:GetEyeTrace()
			ext("before_entity_spawn")
			local ent = ents.Create(class)
			if not IsValid(ent) then pl:ChatPrint("No entity " .. class) return end
			ent:SetPos(tr.HitPos + tr.HitNormal * 4)
			ent:SetAngles(Angle(0, pl:EyeAngles().yaw + 180, 0))
			if class:sub(1, 11) == "projectile_" then ent:SetOwner(pl) end
			if ent.SetObjectOwner then ent:SetObjectOwner(pl) end
			ent:Spawn()
			if kind ~= "" then ext("set_up_entity", ent, kind) end
			local phys = ent:GetPhysicsObject()
			if IsValid(phys) then phys:EnableMotion(false) end
			if ent.DieTime then ent.DieTime = CurTime() + 3600 end
			if ent.SetBuilt then ent:SetBuilt(true) end
		end)
		-- Side by side: two bots in front of the player holding the same gun (or playing the same
		-- zombie class), the left one drawn with SCK, the right one baked.
		local side_bots, side_walk, side_attack = {}, false, false
		-- Both bots in the same player model (a human's is the player's own), so only the gun differs.
		local function stand(bot, pl, pos, yaw)
			if not IsValid(bot) or not IsValid(pl) then return end
			if bot:Team() == TEAM_HUMAN then bot:SetModel(pl:Team() == TEAM_HUMAN and pl:GetModel() or "models/player/kleiner.mdl") end
			bot:SetPos(pos)
			bot:SetEyeAngles(Angle(0, yaw, 0))
			bot.SCKBakeYaw = yaw
			bot:GodEnable()
			bot:Freeze(not side_walk)
			local wep = bot:GetActiveWeapon()
			say("SIDE ", bot:Nick(), " ", bot:GetNWString("sckbake_side"), " holds ", IsValid(wep) and wep:GetClass() or "nothing",
				" at ", tostring(pos), " facing ", yaw)
		end
		-- ZS's bot AI keeps turning a frozen bot; the side by side ones hold still, facing the player,
		-- or (bake_side walk) walk toward the player and back in step, to see the guns move.
		-- The wave's zombie bot respawns and would hunt the player: here it stays hidden and still.
		hook.Add("PlayerSpawn", "sck_bake_idle_zombie", function(pl)
			if not pl:IsBot() or pl:Nick() ~= "sckzombie" then return end
			timer.Simple(0.2, function()
				if not IsValid(pl) then return end
				pl:SetNoDraw(true)
				pl:SetNotSolid(true)
				pl:DrawShadow(false)
				pl:GodEnable()
				pl:Freeze(true)
			end)
		end)
		hook.Add("StartCommand", "sck_bake_side", function(bot, cmd)
			if bot:IsBot() and bot:Nick() == "sckzombie" then
				cmd:ClearMovement()
				cmd:ClearButtons()
				return
			end
			if not bot.SCKBakeYaw then return end
			cmd:ClearMovement()
			cmd:ClearButtons()
			cmd:SetViewAngles(Angle(0, bot.SCKBakeYaw, 0))
			if side_walk then cmd:SetForwardMove(math.floor(CurTime() / 1.2) % 2 == 0 and 200 or -200) end
			-- bake_side attack: a swing about every second, to see attack animations.
			if side_attack and CurTime() % 1 < 0.1 then cmd:SetButtons(IN_ATTACK) end
		end)
		-- A redeemed bot respawns with the starting loadout: the gun is handed over after that.
		local function arm(bot, what, zombie)
			if zombie then return become_zombie(bot, zombie.Index, zombie.SWEP) end
			if bot:Team() ~= TEAM_HUMAN and bot.Redeem then bot:Redeem() end
			timer.Simple(0.5, function()
				if IsValid(bot) then give(bot, what) end
			end)
		end
		-- Ahead of the player, short of walls and props (a player's hull of room each).
		local function side_spot(pl, ang, side, reach)
			local start = pl:GetPos() + Vector(0, 0, 4) + ang:Right() * side
			local tr = util.TraceHull({start = start, endpos = start + ang:Forward() * reach, mins = Vector(-16, -16, 0),
				maxs = Vector(16, 16, 72), mask = MASK_PLAYERSOLID, filter = player.GetAll()})
			return tr.HitPos, tr.Fraction * reach
		end
		-- Spaced by how big the bots are drawn (a zombie class's tentacles and bosses reach far past
		-- its hull): the way the player faces if there's room, else the first of eight around them that
		-- has it (the player is turned to face it).
		local function side_spots(pl, radius)
			local side = math.max(36, radius * 1.1)
			local reach = 94 + side * 1.5
			local best
			for turn = 0, 7 do
				local ang = Angle(0, pl:EyeAngles().yaw + turn * 45, 0)
				local places, room = {}, math.huge
				for i = 1, 2 do
					local pos, dist = side_spot(pl, ang, i == 1 and -side or side, reach)
					places[i], room = pos, math.min(room, dist)
				end
				if room >= reach * 0.6 then return places, ang, true end
				if not best or room > best.room then best = {places = places, ang = ang, room = room} end
			end
			return best.places, best.ang, false
		end
		-- Armed first, then measured and stood in front of the player once they've spawned as it.
		local function place_side(pl, what)
			local zombie = find_zombie(what)
			for i, bot in ipairs(side_bots) do
				if IsValid(bot) then
					bot:SetNWString("sckbake_side", i == 1 and "sck" or "baked")
					bot.SCKBakeYaw = nil
					arm(bot, what, zombie)
				end
			end
			timer.Simple(1, function()
				if not IsValid(pl) then return end
				local radius = 0
				for _, bot in ipairs(side_bots) do
					if IsValid(bot) then radius = math.max(radius, bot:GetModelRadius() * bot:GetModelScale()) end
				end
				local places, ang, roomy = side_spots(pl, radius)
				if not roomy then pl:ChatPrint("Cramped here: the bots stand as far out as there's room") end
				pl:SetEyeAngles(Angle(10, ang.yaw, 0))
				for i, bot in ipairs(side_bots) do stand(bot, pl, places[i], ang.yaw + 180) end
			end)
		end
		-- bake_goto x y z [pitch yaw [duck]]: where the player stands and looks (no sv_cheats needed).
		concommand.Add("bake_goto", function(pl, _, args)
			local n = {}
			for i = 1, 5 do n[i] = tonumber(args[i]) end
			if not IsValid(pl) or not (n[1] and n[2] and n[3]) then return end
			pl:SetPos(Vector(n[1], n[2], n[3]))
			pl:SetVelocity(-pl:GetVelocity())
			if n[4] and n[5] then pl:SetEyeAngles(Angle(n[4], n[5], 0)) end
			pl:ConCommand(args[6] == "duck" and "+duck" or "-duck")
		end)
		-- bake_view 1|2 [around [distance [pitch [duck]]]]: the player looks at a side bot from where it
		-- is now (around: degrees from its front; 1 is the SCK one).
		concommand.Add("bake_view", function(pl, _, args)
			local bot = side_bots[tonumber(args[1]) or 1]
			if not IsValid(pl) or not IsValid(bot) then return end
			local yaw = (bot.SCKBakeYaw or bot:EyeAngles().yaw) + (tonumber(args[2]) or 0)
			local from = bot:GetPos() + Angle(0, yaw, 0):Forward() * (tonumber(args[3]) or 45)
			pl:SetPos(from)
			pl:SetVelocity(-pl:GetVelocity())
			pl:SetEyeAngles(Angle(tonumber(args[4]) or 10, yaw + 180, 0))
			pl:ConCommand(args[5] == "duck" and "+duck" or "-duck")
		end)
		-- bake_side_body <model> [parts...]: the right-hand bot in another body model, drawn with SCK
		-- minus the parts named (a part the new body has built in), next to the left one as it is now.
		concommand.Add("bake_side_body", function(pl, _, args)
			local now, new = side_bots[1], side_bots[2]
			if not IsValid(pl) or not IsValid(now) or not IsValid(new) or not args[1] then return end
			now:SetNWString("sckbake_side", "sck")
			new:SetNWString("sckbake_side", "body")
			new:SetNWString("sckbake_hide", table.concat(args, " ", 2))
			new:SetModel(args[1])
		end)
		-- bake_side_model 1|2 <model>: one side bot in another body model (with bake_side_ref_parts: the
		-- old look of a class whose SCK went into its model, next to the new one).
		concommand.Add("bake_side_model", function(pl, _, args)
			local bot = side_bots[tonumber(args[1]) or 0]
			if IsValid(pl) and IsValid(bot) and args[2] then bot:SetModel(args[2]) end
		end)
		-- bake_spawn_ragdoll <model> [group=value ...]: the model as a physics ragdoll dropped in front of
		-- you, to check its ragdoll (.phy) on its own: a class whose death leaves no corpse still has one.
		concommand.Add("bake_spawn_ragdoll", function(pl, _, args)
			if not IsValid(pl) or not args[1] then return end
			local rag = ents.Create("prop_ragdoll")
			if not IsValid(rag) then return end
			rag:SetModel(args[1])
			rag:SetPos(pl:GetPos() + Angle(0, pl:EyeAngles().y, 0):Forward() * 70 + Vector(0, 0, 40))
			rag:SetAngles(Angle(0, pl:EyeAngles().y + 180, 0))
			rag:Spawn()
			for i = 2, #args do
				local name, value = string.match(args[i], "^(.-)=(%d+)$")
				local group = name and rag:FindBodygroupByName(name)
				if group and group >= 0 then rag:SetBodygroup(group, tonumber(value)) end
			end
			MsgN("[SCKBAKE] RAGDOLL ", args[1], " parts ", rag:GetPhysicsObjectCount())
			timer.Simple(15, function() if IsValid(rag) then rag:Remove() end end)
		end)
		-- bake_side_weapon <weapon class>: both side bots switch to another weapon they carry (a zombie
		-- class with two), so each one's look can be compared.
		concommand.Add("bake_side_weapon", function(pl, _, args)
			if not IsValid(pl) or not args[1] then return end
			for _, bot in ipairs(side_bots) do
				if IsValid(bot) then
					if not bot:HasWeapon(args[1]) then bot:Give(args[1]) end
					bot:SelectWeapon(args[1])
					local wep = bot:GetActiveWeapon()
					MsgN("[SCKBAKE] WEAPON ", bot:Nick(), " holds ", IsValid(wep) and wep:GetClass() or "nothing")
				end
			end
		end)
		-- bake_side_bodygroup 1|2 <group name> <value>: switch a bodygroup on a side bot's body (a weapon
		-- built into a body model as its own bodygroup, e.g. "weapon" 1 = gone).
		concommand.Add("bake_side_bodygroup", function(pl, _, args)
			local bot = side_bots[tonumber(args[1]) or 0]
			local group = IsValid(bot) and args[2] and bot:FindBodygroupByName(args[2])
			if not IsValid(pl) or not group or group < 0 then MsgN("[SCKBAKE] BODYGROUP none: ", tostring(args[2])) return end
			bot:SetBodygroup(group, tonumber(args[3]) or 0)
			MsgN("[SCKBAKE] BODYGROUP ", bot:Nick(), " ", args[2], " (", group, ") = ", bot:GetBodygroup(group), " of ", bot:GetBodygroupCount(group))
		end)
		concommand.Add("bake_side", function(pl, _, args)
			if not IsValid(pl) then return end
			if args[1] == "off" then
				for _, bot in ipairs(side_bots) do
					if IsValid(bot) then bot:Kick("") end
				end
				side_bots = {}
				return
			end
			if args[1] == "walk" then
				side_walk = not side_walk
				for _, bot in ipairs(side_bots) do
					if IsValid(bot) then bot:Freeze(not side_walk) end
				end
				pl:ChatPrint(side_walk and "The bots walk back and forth (bake_side walk again to stop)" or "The bots stand still")
				return
			end
			if args[1] == "attack" then
				side_attack = not side_attack
				-- A frozen player can't swing; the bots stay put anyway (their moves are cleared).
				for _, bot in ipairs(side_bots) do
					if IsValid(bot) then bot:Freeze(not (side_attack or side_walk)) end
				end
				pl:ChatPrint(side_attack and "The bots swing (bake_side attack again to stop)" or "The bots stop swinging")
				return
			end
			-- bake_side kill: both bots die where they stand, to see their ragdolls (bake_side again
			-- brings them back).
			if args[1] == "kill" then
				for _, bot in ipairs(side_bots) do
					if IsValid(bot) then
						bot:GodDisable()
						bot:Freeze(false)
						bot:Kill()
					end
				end
				return
			end
			local what = args[1]
			if not what then
				local wep = pl:GetActiveWeapon()
				if not IsValid(wep) then pl:ChatPrint("Hold a weapon, or name one: bake_side weapon_zs_rifle") return end
				what = (not TEAM_HUMAN or pl:Team() == TEAM_HUMAN) and wep:GetClass() or (pl.GetZombieClassTable and pl:GetZombieClassTable() or {}).Name or wep:GetClass()
			end
			if not find_zombie(what) and not weapons.GetStored(what) then pl:ChatPrint("No weapon or zombie class " .. what) return end
			local fresh = false
			for i = 1, 2 do
				if not IsValid(side_bots[i]) then
					side_bots[i] = player.CreateNextBot("sckside" .. i)
					fresh = true
				end
			end
			-- A new bot needs a moment to spawn before it can be given anything.
			timer.Simple(fresh and 2 or 0, function()
				if IsValid(pl) then place_side(pl, what) end
			end)
		end)
		hook.Add("OnLuaError", "sck_bake", function(err) say("LUAERROR ", tostring(err)) end)
		return
	end

	hook.Add("PlayerInitialSpawn", "sck_bake", function(pl)
		if pl:IsBot() or host then return end
		host = pl
		timer.Simple(3, start_wave)
		timer.Simple(8, go_to_spot)
		timer.Simple(15, function()
			build_steps()
			for _, s in ipairs(steps) do
				timer.Simple(s[1], function()
					local ok, err = pcall(s[2])
					if not ok then say("FAIL ", err) end
				end)
			end
		end)
	end)
	hook.Add("OnLuaError", "sck_bake", function(err) say("LUAERROR ", tostring(err)) end)
	return
end

----------------------------------------------------------------------------------------------------
-- Test: client, the baked draw (works like the planned feature)
----------------------------------------------------------------------------------------------------
-- The server and the viewmodel are unchanged: SCK skips the baked parts and one clientside model
-- draws them. Its bones are the weapon's SCK root parts, set every frame with SCK's own maths
-- (GetSCKElementOrientation in cl_sck.lua) from the weapon's table.
local function set_roots(ent)
	local roots = ent.SCKRoots
	if not roots then return end
	for i = 0, ent:GetBoneCount() - 1 do
		local r = roots[i]
		if r then ent:SetBoneMatrix(i, r) end
	end
end

-- SCKRotateNoAlloc: yaw about up, pitch about the new right, roll about the new forward.
local function sck_rotate(ang, delta)
	if delta.y ~= 0 then local axis = Vector(0, 0, 1) axis:Rotate(ang) ang:RotateAroundAxis(axis, delta.y) end
	if delta.p ~= 0 then local axis = Vector(0, -1, 0) axis:Rotate(ang) ang:RotateAroundAxis(axis, delta.p) end
	if delta.r ~= 0 then local axis = Vector(1, 0, 0) axis:Rotate(ang) ang:RotateAroundAxis(axis, delta.r) end
end

-- A part's position and angles through its rel chain, starting at the anchor bone at the origin.
local ORIGIN = {LookupBone = function() return 0 end, GetBoneMatrix = function() return Matrix() end}
local function orient(elements, name, default_bone, memo)
	local done = memo[name]
	if done then return done[1], done[2] end
	local el = part(elements, name)
	if not el then return end
	local pos, ang
	if el.rel and el.rel ~= "" then
		local ppos, pang = orient(elements, el.rel, default_bone, memo)
		if not ppos then return end
		pos, ang = ppos, Angle(pang.p, pang.y, pang.r)
	else
		pos, ang = Vector(), Angle()
	end
	local p = el.pos
	if p and (p.x ~= 0 or p.y ~= 0 or p.z ~= 0) then
		local off = Vector(p.x, -p.y, p.z)
		off:Rotate(ang)
		pos = pos + off
	end
	if el.angle then sck_rotate(ang, el.angle) end
	memo[name] = {pos, ang}
	return pos, ang
end

-- A part's size as x, y, z (a Vector, or a list from the manifest).
local function size_xyz(s)
	if not s then return 1, 1, 1 end
	return s.x or s[1] or 1, s.y or s[2] or 1, s.z or s[3] or 1
end

-- A comparison screenshot waiting for its frame, and one in progress (which redraw, which weapon).
local pending, shot_mode, shot_frame

-- Of a moving part's baked rest sizes, the one the weapon's table is closest to (exact at rest).
local abs, log, max = math.abs, math.log, math.max
local function rest_variant(plan, elements, count)
	local variant, best = 1, nil
	for k = 1, count do
		local score = 0
		for _, bone in ipairs(plan.bones) do
			local ref = bone.sizes and bone.sizes[k]
			local el = ref and part(elements, bone.element)
			if el then
				local x, y, z = size_xyz(el.size)
				score = score + abs(log(max(abs(x), 1e-6) / abs(ref[1]))) + abs(log(max(abs(y), 1e-6) / abs(ref[2])))
					+ abs(log(max(abs(z), 1e-6) / abs(ref[3])))
			end
		end
		if not best or score < best - 1e-9 then variant, best = k, score end
	end
	return variant
end

-- The baked model's entity, made the way SCK makes its props (CreateSCKModels in cl_sck.lua): a
-- client prop parented to the weapon. How the engine lights a model depends on what kind of entity
-- it is (a viewmodel-group model is not lit where it stands).
local function make_model(self, path)
	local m = ents.CreateClientProp()
	if not IsValid(m) then return end
	m:SetModel(path)
	m:SetPos(self:GetPos())
	m:SetAngles(self:GetAngles())
	m:SetParent(self)
	m:SetNoDraw(true)
	m:Spawn()
	return m
end

-- The part at the top of a part's rel chain (whose bone anchors it).
local function root_of(elements, name)
	local seen = {}
	while part(elements, name) and part(elements, name).rel and part(elements, name).rel ~= "" and not seen[name] do
		seen[name] = true
		name = part(elements, name).rel
	end
	return name
end

-- The hidden prop whose bones a bbp part's baked bones copy: made like SCK's props (CreateSCKModels
-- in cl_sck.lua) and set up each draw the way SCK's draw sets its prop up (place and angles, size,
-- bonemerge or bbp parent), then its bones are built, weapon code included.
-- merged: the bake took the part as bonemerged (SCK's bonemerge field, or weapon code that does
-- SetParent(vm) + EF_BONEMERGE on its model, like merged hands): the proxy is merged too.
local function set_up_proxy(self, m, name, el, anchor, pos, ang, mode, merged)
	m.SCKProxies = m.SCKProxies or {}
	local p = m.SCKProxies[name]
	if not IsValid(p) or p.SCKModel ~= el.model then
		-- (Weapon code changed the part's model: the old prop goes after this frame, since an entity
		-- can't be removed while rendering.)
		if IsValid(p) then SafeRemoveEntityDelayed(p, 0) end
		p = ents.CreateClientProp()
		if not IsValid(p) then return nil end
		p:SetModel(el.model)
		p:SetPos(self:GetPos())
		p:SetAngles(self:GetAngles())
		p:SetParent(self)
		p:SetNoDraw(true)
		p:Spawn()
		p:SetLOD(0)
		if isfunction(el.bbp) then p:AddCallback("BuildBonePositions", el.bbp) end
		p.SCKModel = el.model
		m.SCKProxies[name] = p
	end
	local frame = Matrix(anchor)
	local offset = Matrix()
	offset:SetTranslation(pos)
	offset:SetAngles(ang)
	frame:Mul(offset)
	p:SetPos(frame:GetTranslation())
	p:SetAngles(frame:GetAngles())
	p.ModelMatrixScale = el.size
	local owner = self:GetOwner()
	if el.bonemerge or merged then
		local parent = mode == "w" and owner or IsValid(owner) and owner:GetViewModel()
		if IsValid(parent) and p:GetParent() ~= parent then p:SetParent(parent) end
		if not p.SCKMerged then
			p:AddEffects(EF_BONEMERGE)
			p.SCKMerged = true
		end
	end
	if mode == "w" and IsValid(owner) and p:GetParent() ~= owner then p:SetParent(owner) end
	p:InvalidateBoneCache()
	p:SetupBones()
	return p
end

-- Draws one baked piece (only_pass: just that one of its passes). Returns false (drawing nothing)
-- if a moving or bonemerged part can't be placed.
local function draw_piece(self, key, piece, skin, elements, source, flip, default_bone, mode, group, only_pass)
	local passes = piece.passes[mode]
	if #passes == 0 then return true end
	local m = self[key]
	if not IsValid(m) then
		m = make_model(self, piece.model)
		if not IsValid(m) then return false end
		m:SetNoDraw(true)
		m:AddCallback("BuildBonePositions", set_roots)
		m:SetSkin(piece.skins and skin or 0)
		m.SCKBoneIds = {}
		for _, b in ipairs(piece.bones) do m.SCKBoneIds[b.name] = m:LookupBone(b.name) end
		self[key] = m
		self.SCKBakeModels = self.SCKBakeModels or {}
		self.SCKBakeModels[#self.SCKBakeModels + 1] = m
	end
	-- A static bone's offset from its anchor bone (the SCK chain) never changes, so it is worked out
	-- once; each frame is one bone read and one multiply. Sizes are baked into the mesh: a bone that
	-- scales would darken the lighting (the engine doesn't re-normalize normals on it). A moving
	-- part's bone (the weapon's code changes its pos, angle or size) is worked out every frame from
	-- the table, the way SCK does, and scaled only while its size differs from every baked rest size.
	local plan = m.SCKPlan
	if not plan or plan.elements ~= elements then
		plan = {elements = elements, bones = {}, byName = {}}
		for _, b in ipairs(piece.bones) do
			if not b.mode or b.mode == mode then
				local id = m.SCKBoneIds[b.name]
				local root = root_of(elements, b.element)
				local anchor = part(elements, root) and (part(elements, root).bone or default_bone)
				local pos, ang
				if id and anchor and anchor ~= "" then pos, ang = orient(elements, b.element, anchor, {}) end
				-- (A bonemerged part's bone without vertices isn't in the model; it is still worked out,
				-- for the bones below it.)
				if pos or b.merge then
					local offset = Matrix()
					if pos then
						offset:SetTranslation(pos)
						offset:SetAngles(ang)
					end
					local bone = {id = id, anchor = pos and anchor or nil, offset = offset, result = Matrix(), element = b.element}
					if b.moving then bone.moving, bone.sizes, bone.scale = true, b.sizes, Matrix() end
					if b.merge then
						local l = b["local"]
						bone.merge, bone.parent, bone.chain, bone.proxy = b.merge, b.parent, b.chain, b.proxy
						bone.localm = Matrix({{l[1], l[2], l[3], l[4]}, {l[5], l[6], l[7], l[8]}, {l[9], l[10], l[11], l[12]}, {l[13], l[14], l[15], l[16]}})
					end
					plan.bones[#plan.bones + 1] = bone
					plan.byName[b.name] = bone
				elseif b.moving then
					return false
				end
			end
		end
		m.SCKPlan = plan
		m.SCKRoots = {}
	end
	local count = 1
	for _, n in ipairs(piece.variants or {}) do count = max(count, n) end
	local variant = count > 1 and rest_variant(plan, elements, count) or 1
	local anchors, origin, memo, proxies = {}, nil, nil, {}
	local function anchor_of(name)
		local a = anchors[name]
		if a == nil then
			local src = source:LookupBone(name)
			local mat = src and source:GetBoneMatrix(src)
			if mat then
				-- The anchor bone's position and angles (scale dropped, roll flipped on a ViewModelFlip viewmodel).
				local ang = mat:GetAngles()
				if flip then ang.r = -ang.r end
				a = Matrix()
				a:SetTranslation(mat:GetTranslation())
				a:SetAngles(ang)
			end
			anchors[name] = a or false
		end
		return a
	end
	-- A part whose bones weapon code sets (bbp): its bones come from a hidden prop set up the way SCK
	-- sets up its own (same place, size, parent, bonemerge and bone callback), once per draw.
	local function proxy_for(name)
		if proxies[name] == nil then
			local el = part(elements, name)
			local root = el and root_of(elements, name)
			local anchor = root and (part(elements, root).bone or default_bone)
			memo = memo or {}
			local pos, ang
			if anchor and anchor ~= "" then pos, ang = orient(elements, name, anchor, memo) end
			local a = pos and anchor_of(anchor)
			proxies[name] = a and set_up_proxy(self, m, name, el, a, pos, ang, mode, true) or false
		end
		return proxies[name]
	end
	local stamp = (plan.stamp or 0) + 1
	plan.stamp = stamp
	for _, bone in ipairs(plan.bones) do
		-- A bonemerged part's bone: the skeleton's bone of the same name, as the engine's bonemerge
		-- copies it; a bone the skeleton lacks follows its parent bone as posed in the file. Parents
		-- come before children.
		if bone.merge then
			local from = bone.proxy and proxy_for(bone.element) or source
			if not from then return false end
			local sid = from:LookupBone(bone.merge)
			local copied = sid and from:GetBoneMatrix(sid)
			local parent = bone.parent and plan.byName[bone.parent]
			-- A root bone the skeleton lacks (a poison zombie body has a
			-- ValveBiped.Bip01 the zombine doesn't): where the engine's bonemerge puts it isn't worked
			-- out here, so on a world model it's read off a hidden prop set up the way SCK sets the part
			-- up (as for bbp parts), the engine's own answer (measured exact). Not on a viewmodel: there
			-- it came out 1-4% off while animating, so SCK keeps drawing those.
			local proxied = false
			if mode == "w" and not copied and not (parent and parent.stamp == stamp) and not bone.chain and not bone.proxy then
				local px = proxy_for(bone.element)
				local pid = px and px:LookupBone(bone.merge)
				copied = pid and px:GetBoneMatrix(pid)
				proxied = copied ~= nil
			end
			if shot_mode then
				-- For the test's log of how each bonemerged bone was placed (see take_shot).
				m.SCKMerge = m.SCKMerge or {}
				m.SCKMerge[bone.merge] = proxied and "proxy" or copied and "copied" or parent and "parent" or "frame"
			end
			if copied then
				bone.result:Set(copied)
			elseif parent and parent.stamp == stamp then
				bone.result:Set(parent.result)
				bone.result:Mul(bone.localm)
			elseif bone.chain then
				-- No vertices, only bones below it, which may all be copied: left unplaced; a bone
				-- that would follow it can't be placed either.
				if bone.id then m.SCKRoots[bone.id] = nil end
				continue
			else
				-- Not even the hidden prop has it: SCK draws the weapon.
				return false
			end
			bone.stamp = stamp
			if bone.id then m.SCKRoots[bone.id] = bone.result end
			origin = origin or bone.result:GetTranslation()
			continue
		end
		local a = anchor_of(bone.anchor)
		if a then
			if bone.moving then
				memo = memo or {}
				local pos, ang = orient(elements, bone.element, bone.anchor, memo)
				if not pos then return false end
				bone.offset:SetTranslation(pos)
				bone.offset:SetAngles(ang)
			end
			bone.result:Set(a)
			bone.result:Mul(bone.offset)
			if bone.moving then
				local ref = bone.sizes[variant] or bone.sizes[1]
				local x, y, z = size_xyz(part(elements, bone.element).size)
				if shot_mode then
					-- For the test's check of where each moving part went (see take_shot).
					m.SCKPlaced = m.SCKPlaced or {}
					m.SCKPlaced[bone.element] = {pos = bone.result:GetTranslation(), ang = bone.result:GetAngles(), size = {x, y, z}}
				end
				if x ~= ref[1] or y ~= ref[2] or z ~= ref[3] then
					bone.scale:Identity()
					bone.scale:Scale(Vector(x / ref[1], y / ref[2], z / ref[3]))
					bone.result:Mul(bone.scale)
				end
			end
			bone.stamp = stamp
			if bone.id then m.SCKRoots[bone.id] = bone.result end
			origin = origin or a:GetTranslation()
		else
			m.SCKRoots[bone.id] = nil
		end
	end
	if not origin then return true end
	-- The engine lights the whole model from one point: the entity's origin (the model's
	-- $illumposition is 0 0 0). Its bones are placed in world space, so the origin moves nothing on
	-- screen; it goes to the middle of the gun (worked out by the bake, on the gun's main bone), the
	-- closest one point gets to SCK lighting each part where it is. Light groups (parts SCK lights
	-- far from there) are drawn in passes of their own with their own lighting origin, below.
	local light = piece.light and piece.light[mode]
	local main = light and plan.byName[light.bone]
	m:SetPos(main and m.SCKRoots[main.id] and main.result * Vector(light.pos[1], light.pos[2], light.pos[3]) or origin)
	m:InvalidateBoneCache()
	m:SetupBones()
	-- Each pass draws the model once with its bodygroups shown (view/world parts, blend layers); a
	-- group with moving parts has a submodel per rest size, then the blank one.
	-- Groups SCK draws with the engine's lighting off get their own passes, drawn the same way; and
	-- with ZS's "no light on weapon models" option a human's world model is drawn that way whole.
	local groups = m:GetNumBodyGroups()
	if not piece.unlitSet then
		piece.unlitSet = {}
		for _, g in ipairs(piece.unlit or {}) do piece.unlitSet[g] = true end
	end
	local owner = self:GetOwner()
	local all_unlit = mode == "w" and ext("world_unlit", owner) or false
	-- See-through parts: render.SetBlend with their colour's alpha, on top of the draw's own blend
	-- (a teammate's see-through world model), as SCK does.
	local base_blend = render.GetBlend()
	if not piece.screenSet then
		piece.screenSet = {}
		for _, g in ipairs(piece.screen or {}) do piece.screenSet[g] = true end
	end
	for index, pass in ipairs(passes) do
		if only_pass and index ~= only_pass then continue end
		local show, unlit, blend, screen = {}, all_unlit, 1, false
		for _, g in ipairs(pass) do
			show[g] = true
			unlit = unlit or piece.unlitSet[g]
			screen = screen or piece.screenSet[g]
			blend = math.min(blend, piece.blend and piece.blend[g + 1] or 1)
		end
		for j = 0, groups - 1 do
			local subs = piece.variants and piece.variants[j + 1] or 1
			m:SetBodygroup(j, show[j] and (subs > 1 and variant - 1 or 0) or subs)
		end
		-- Parts that draw the screen behind them (Refract): the screen as it is now, with what SCK
		-- drew before them.
		if screen then render.UpdateRefractTexture() end
		if unlit then render.SuppressEngineLighting(true) end
		if blend < 1 then render.SetBlend(base_blend * blend) end
		-- A light group: parts SCK lights far from the rest, lit from their own point (the bake's
		-- light_clusters), so highlights land where SCK has them.
		-- (SetRenderOrigin moves only where the engine lights the model from: its bones are placed in
		-- world space. render.SetLightingOrigin does nothing here, measured.)
		local own = piece.passLight and piece.passLight[mode] and piece.passLight[mode][index]
		local own_bone = own and plan.byName[own.bone]
		own = own_bone and m.SCKRoots[own_bone.id] and own_bone.result * Vector(own.pos[1], own.pos[2], own.pos[3])
		if own then m:SetRenderOrigin(own) end
		m:DrawModel()
		if own then m:SetRenderOrigin() end
		-- SCK lets flashlights and projected lights fall on viewmodel parts (cl_sck.lua).
		if mode == "v" then render.RenderFlashlights(function() m:DrawModel() end) end
		if blend < 1 then render.SetBlend(base_blend) end
		if unlit then render.SuppressEngineLighting(false) end
	end
	return true
end

-- Has weapon code changed anything about a moving part that the bake took as fixed (its model,
-- material, colour, skin, what it hangs on, or hidden it)? Then SCK draws the weapon instead.
local function part_changed(el, c, ignore_hide)
	if not el then return true end
	if not el.SCKBakeHide and (el.hide and not ignore_hide or (el.model or "") ~= (c.model or "")) then return true end
	if (el.material or "") ~= (c.material or "") or (el.skin or 0) ~= (c.skin or 0) or (el.rel or "") ~= (c.rel or "")
		or (el.bone or "") ~= (c.bone or "") then return true end
	local col, cc = el.color, c.color
	return col and cc and (col.r ~= cc[1] or col.g ~= cc[2] or col.b ~= cc[3] or (col.a or 255) ~= (cc[4] or 255))
end

local function changed_part(elements, check, ignore_hide)
	for name, c in pairs(check) do
		if part_changed(part(elements, name), c, ignore_hide) then return name end
	end
end

-- Every changed part, for the test's report: the tool keeps them in SCK on the next try.
local function changed_parts(elements, check, ignore_hide)
	local out = {}
	for name, c in pairs(check) do
		if part_changed(part(elements, name), c, ignore_hide) then out[#out + 1] = name end
	end
	return out
end

-- One model per piece (more than one only past Source's per-model limits), placed alike.
-- SCK sets each tinted part's colour itself, whatever colour weapon code left set (a branch
-- that darkens its base viewmodel, with SCK drawing before that is reset); the baked tints are in
-- the materials, so the model draws at colour 1 and the previous colour is put back.
-- Returns false when SCK has to draw the weapon instead (a moving part changed beyond what the bake
-- follows); the test reports it once per weapon.
local fallback_told = {}
local function draw_baked(self, key, w, elements, source, flip, default_bone, mode, group)
	-- Every baked part against the weapon's live table, once per table: a weapon that builds or
	-- swaps its SCK tables in code (in Initialize, by state) may not have what was baked.
	if not elements then return false end
	w.tables = w.tables or setmetatable({}, {__mode = "k"})
	local seen = w.tables[elements]
	if seen == nil then
		seen = changed_part(elements, w.parts[mode], true) or false
		w.tables[elements] = seen
		if seen and next(elements) == nil then
			-- The table is empty now (its parts moved into a model): nothing to draw, one line not one per part
			say("STALE ", w.class, " ", mode, ": no SCK parts any more (moved into a model?), the old bake isn't used; bake again to drop it")
		elseif seen then
			for _, name in ipairs(changed_parts(elements, w.parts[mode], true)) do
				say("MISMATCH ", w.class, " ", mode, ": its part ", name, " isn't what was baked, SCK draws it")
			end
		end
	end
	if seen then return false end
	if changed_part(elements, w.check[mode]) then
		for _, name in ipairs(changed_parts(elements, w.check[mode])) do
			local told = w.class .. " " .. mode .. " " .. name
			if not fallback_told[told] then
				fallback_told[told] = true
				say("FALLBACK ", w.class, " ", mode, ": weapon code changed part ", name, ", SCK draws it")
			end
		end
		return false
	end
	local r, g, b = render.GetColorModulation()
	render.SetColorModulation(1, 1, 1)
	local drawn = true
	if #w.pieces == 1 then
		drawn = draw_piece(self, key .. 1, w.pieces[1], w.skin, elements, source, flip, default_bone, mode, group)
	else
		-- A weapon split over several models: their passes interleaved in SCK's draw order.
		local order = {}
		for i, piece in ipairs(w.pieces) do
			for p, at in ipairs(piece.passOrder and piece.passOrder[mode] or {}) do order[#order + 1] = {i, p, at} end
			if not piece.passOrder then order[#order + 1] = {i, nil, 0} end
		end
		table.sort(order, function(a, b2) return a[3] < b2[3] or a[3] == b2[3] and (a[1] < b2[1] or a[1] == b2[1] and (a[2] or 0) < (b2[2] or 0)) end)
		for _, o in ipairs(order) do
			drawn = draw_piece(self, key .. o[1], w.pieces[o[1]], w.skin, elements, source, flip, default_bone, mode, group, o[2]) and drawn
		end
	end
	render.SetColorModulation(r, g, b)
	if not drawn and not fallback_told[w.class .. mode] then
		fallback_told[w.class .. mode] = true
		say("FALLBACK ", w.class, " ", mode, ": a moving or bonemerged part couldn't be placed, SCK draws it")
	end
	return drawn
end

-- How see-through a world model's parts are drawn: the owner's colour alpha, or the gamemode's own
-- rule (sck_bake.local.lua: its SCK's alpha, e.g. teammates drawn see-through).
local function draw_alpha(owner)
	if not owner:IsPlayer() then return 1 end
	return ext("draw_alpha", owner) or owner:GetColor().a / 255
end

-- Only SCK's two draw calls change for a baked weapon; every visibility rule around them stays.
-- They live on the Entity metatable (which shadows weapon fields), and cl_sck.lua loads after
-- autorun files, so they are wrapped once the gamemode is up. The baked model draws first; SCK then
-- draws the parts it still owns (glows end up on top, as before).
SCKBAKE_Baked = SCKBAKE_Baked or {}
local meta = FindMetaTable("Entity")
local sck_view, sck_world
-- The game's weapons carry the stock SCK code themselves (see wrap_stock_weapons).
local stock_sck = false

-- A comparison screenshot draws the same frame twice: SCK, then baked. For the baked one, the baked
-- parts are hidden from SCK for that one draw (SCK skips parts with "hide").
-- In play, SCK keeps its full tables and the baked parts are hidden from it per draw, so the side
-- by side bots (bake_side) can each be drawn their own way.
SCKBAKE_Looks = SCKBAKE_Looks or {}
local function baked_for(self)
	if shot_mode then
		local w = shot_mode.w
		return shot_mode.mode == "baked" and w and w.class == self:GetClass() and w or nil, true
	end
	if JOB.mode == "play" then
		local owner = self:IsWeapon() and self:GetOwner()
		local side = IsValid(owner) and owner:GetNWString("sckbake_side", "") or ""
		if side == "sck" or side == "body" then return nil, true end
		if side == "baked" then return SCKBAKE_Looks[self:GetClass()], true end
		return SCKBAKE_Baked[self:GetClass()], true
	end
	-- Installed: SCK keeps its full tables and the baked parts are hidden from it per draw.
	return SCKBAKE_Baked[self:GetClass()], JOB.mode == "runtime"
end
local function hide_baked(elements, keep)
	local hidden = {}
	for name, el in pairs(elements or {}) do
		if el.type == "Model" and not keep[tostring(name)] and not el.hide then
			el.hide = true
			hidden[#hidden + 1] = el
		end
	end
	return hidden
end
local function draw_rest(draw, hidden, ...)
	local ok, err = pcall(draw, ...)
	for _, el in ipairs(hidden) do el.hide = nil end
	if not ok then error(err) end
end

-- Weapon code that moves parts runs again for each redraw of the frame and may jitter them at
-- random. SCK's props keep the place they got in the frame's own render (the engine sets a model's
-- bones up once per frame; a SetPos in a redraw of the same frame doesn't move what is drawn). So
-- both redraws get the parts exactly as the frame's own render had them.
local frame_parts = {}
local function same_frame(self, elements, which)
	if not elements then return end
	-- A Model's size is a Vector, a Sprite's {x, y}, a Quad's a number.
	local function size_copy(s)
		if isvector(s) then return Vector(s) end
		if istable(s) then return {x = s.x, y = s.y} end
		return s
	end
	if not shot_mode then
		if not pending or pending.class ~= self:GetClass() then return end
		local snap = {}
		for name, el in pairs(elements) do
			snap[name] = {pos = el.pos and Vector(el.pos), angle = el.angle and Angle(el.angle), size = size_copy(el.size)}
		end
		frame_parts[which] = {frame = FrameNumber(), parts = snap}
		return
	end
	if not shot_frame or shot_frame.class ~= self:GetClass() then return end
	shot_frame[which] = shot_frame[which] + 1
	local own = frame_parts[which]
	if not own or own.frame ~= FrameNumber() then return end
	for name, s in pairs(own.parts) do
		local el = part(elements, name)
		if el then
			if s.pos then el.pos = Vector(s.pos) end
			if s.angle then el.angle = Angle(s.angle) end
			if s.size then el.size = size_copy(s.size) end
		end
	end
end

-- The part-colour redraw (capture_ids): every part's colour put on, and the kept parts hidden, right
-- as SCK draws, then put back.
local function draw_ids(draw, ...)
	local saved = {}
	for el, c in pairs(shot_mode.colors) do
		saved[el] = {el.color, el.surpresslightning, el.hide}
		el.color, el.surpresslightning = c, true
	end
	for el in pairs(shot_mode.hide) do
		saved[el] = saved[el] or {el.color, el.surpresslightning, el.hide}
		el.hide = true
	end
	local ok, err = pcall(draw, ...)
	for el, s in pairs(saved) do el.color, el.surpresslightning, el.hide = s[1], s[2], s[3] end
	if not ok then error(err) end
end

local function wrap_view(self, is_left, is_tpik)
	-- An akimbo weapon draws VElementsR on the right viewmodel and VElementsL on the left, each hand
	-- with its own baked look (cl_sck.lua SCKViewModel).
	local akimbo = self.VElementsL ~= nil
	local elements = akimbo and (is_left and self.VElementsL or self.VElementsR) or self.VElements
	if not is_tpik then same_frame(self, elements, is_left and "l" or "v") end
	if shot_mode and shot_mode.mode == "ids" then return draw_ids(sck_view, self, is_left, is_tpik) end
	local w, in_shot = baked_for(self)
	if w and akimbo and is_left then w = w.left end
	local owner = self:GetOwner()
	if w and w.hasV and not is_tpik and IsValid(owner) then
		local vm = owner:GetViewModel(is_left and 1 or 0)
		local drawn
		if IsValid(vm) then
			local flip = (is_left and self.ViewModelFlipLeft or self.ViewModelFlip) and true or false
			-- PreDrawViewModel left the blend at 0 to hide the base viewmodel; SCK sets it per part.
			render.SetBlend(1)
			drawn = draw_baked(self, is_left and "SCKBakeL" or "SCKBakeV", w, elements or w.allV, vm, flip, nil, "v", RENDERGROUP_VIEWMODEL)
		end
		if in_shot and drawn ~= false then return draw_rest(sck_view, hide_baked(elements, w.keepSet.v), self, is_left, is_tpik) end
	end
	return sck_view(self, is_left, is_tpik)
end
-- Parts a play bot's new body model has built in (bake_side_body), left out of its SCK draw.
-- A part placed on a hidden one (a glow on a part that is now in the body) goes on the hidden part's bone
-- at the same spot, as it would once the part is removed: SCK only moves a hidden part's prop when it
-- draws it, so anything placed on it was left behind.
local function onto_bone(el, parent)
	local ang = Angle(0, 0, 0)
	local pang = parent.angle or Angle(0, 0, 0)
	ang:RotateAroundAxis(ang:Up(), pang.y)
	ang:RotateAroundAxis(ang:Right(), pang.p)
	ang:RotateAroundAxis(ang:Forward(), pang.r)
	local pp = parent.pos or vector_origin
	local base = Vector(pp.x, -pp.y, pp.z)
	local p = el.pos or vector_origin
	local spot = base + ang:Forward() * p.x + ang:Right() * p.y + ang:Up() * p.z
	return Vector(spot.x, -spot.y, spot.z)
end
-- bake_onto_bone px py pz pitch yaw roll cx cy cz: where a part at c on a part at p/angle sits on that
-- part's bone, worked out with the engine's own angle functions (for moving parts off a removed one).
if JOB.mode ~= "runtime" then
	concommand.Add("bake_onto_bone", function(_, _, args)
		local n = {}
		for i = 1, 9 do n[i] = tonumber(args[i]) or 0 end
		local spot = onto_bone({pos = Vector(n[7], n[8], n[9])}, {pos = Vector(n[1], n[2], n[3]), angle = Angle(n[4], n[5], n[6])})
		MsgN(string.format("[SCKBAKE] ONTOBONE %.3f %.3f %.3f", spot.x, spot.y, spot.z))
	end)
end
local function body_hidden(self)
	local owner = JOB.mode == "play" and self:IsWeapon() and self:GetOwner()
	local names = IsValid(owner) and owner:GetNWString("sckbake_hide", "") or ""
	local hidden, moved = {}, {}
	for name in string.gmatch(names, "%S+") do
		local el = self.WElements and self.WElements[name]
		if el and not el.hide then
			el.hide = true
			hidden[#hidden + 1] = el
			for _, child in pairs(self.WElements) do
				if istable(child) and child.rel == name and not child.angle then
					moved[#moved + 1] = {child, child.rel, child.bone, child.pos}
					child.pos, child.rel, child.bone = onto_bone(child, el), el.rel or "", el.bone
				end
			end
		end
	end
	return hidden, moved
end
local function draw_body(self, no_rendermodify)
	local hidden, moved = body_hidden(self)
	local ok, err = pcall(sck_world, self, no_rendermodify)
	for _, el in ipairs(hidden) do el.hide = nil end
	for _, m in ipairs(moved) do m[1].rel, m[1].bone, m[1].pos = m[2], m[3], m[4] end
	if not ok then error(err) end
end
local function wrap_world(self, no_rendermodify)
	same_frame(self, self.WElements, "w")
	if shot_mode and shot_mode.mode == "ids" then return draw_ids(sck_world, self, no_rendermodify) end
	local w, in_shot = baked_for(self)
	if not (w and w.hasW) or no_rendermodify then return draw_body(self, no_rendermodify) end
	if not self:IsWeapon() or stock_sck and not IsValid(self:GetOwner()) then
		-- An entity drawing SCK on itself (a flesh craft), or a dropped weapon with stock SCK (which
		-- draws its parts on its own world model): the parts hang on its own bones. SCK draws
		-- its model first when ShowWorldModel is on, then the parts; the baked parts go in between.
		local tbl = self:GetTable()
		local show = tbl.ShowWorldModel
		if show == nil or show then
			render.SetBlend(ext("model_hidden", tbl) and 0 or 1)
			self:DrawModel()
			render.SetBlend(1)
		end
		local drawn = draw_baked(self, "SCKBakeW", w, self.WElements or w.allW, self, false, "ValveBiped.Bip01_R_Hand", "w", RENDERGROUP_OPAQUE)
		tbl.ShowWorldModel = false
		local ok, err = pcall(function()
			if drawn ~= false then return draw_rest(sck_world, hide_baked(self.WElements, w.keepSet.w), self, no_rendermodify) end
			return sck_world(self, no_rendermodify)
		end)
		tbl.ShowWorldModel = show
		if not ok then error(err) end
		return
	end
	local owner = self:GetOwner()
	-- (The gamemode's own rules may keep some owners on SCK.)
	if not IsValid(owner) or ext("sck_only", owner) then
		return sck_world(self, no_rendermodify)
	end
	-- SCKWorldModel draws the weapon's own world model first, then the parts: the baked parts go in
	-- between (a part bonemerged onto the world model's very surface has to come after it). So the
	-- world model is drawn here, the way SCK does, and SCK is told not to draw it again.
	local tbl = self:GetTable()
	local show = tbl.ShowWorldModel
	-- The gamemode's own rules (sck_bake.local.lua): when its SCK skips an owner's parts, how
	-- see-through they are, and how its world model is blended (hidden: not drawn at all).
	local parts_drawn = not ext("parts_hidden", owner)
	local alpha = parts_drawn and draw_alpha(owner) or 0
	-- A baked part that is a copy of the world model itself covers it whole in SCK (covers_own_model),
	-- whenever the parts are drawn solid (through a see-through copy the model still shows).
	local model_blend = ext("model_hidden", tbl) and 0 or ext("model_blend", owner) or 1
	-- In the gamemode's weapon draw context, as its SCK draws (sck_bake.local.lua, world_context).
	local in_context = LOCAL.world_context or function(fn) return fn() end
	local done, drawn = pcall(in_context, function()
		if (show == nil or show) and model_blend > 0 and not (w.covers.w and alpha >= 0.999) then
			render.SetBlend(model_blend)
			self:DrawModel()
			render.SetBlend(1)
		end
		if parts_drawn and alpha > 0 then
			render.SetBlend(alpha)
			local result = draw_baked(self, "SCKBakeW", w, self.WElements or w.allW, owner, false, "ValveBiped.Bip01_R_Hand", "w", RENDERGROUP_OPAQUE)
			render.SetBlend(1)
			return result
		end
	end)
	if not done then error(drawn) end
	tbl.ShowWorldModel = false
	local ok, err = pcall(function()
		if in_shot and drawn ~= false then return draw_rest(sck_world, hide_baked(self.WElements, w.keepSet.w), self, no_rendermodify) end
		return sck_world(self, no_rendermodify)
	end)
	tbl.ShowWorldModel = show
	if not ok then error(err) end
end
-- A baked part that is a copy of the viewmodel itself covers it whole in SCK (covers_own_model): the
-- baked draw leaves the viewmodel out, the way ZS hides one (blend 0 before the engine draws it;
-- the baked and SCK draws after it set their own).
hook.Add("PreDrawViewModel", "sck_bake_covers", function(vm, pl, wep)
	if not IsValid(wep) or not wep.GetClass then return end
	local w = baked_for(wep)
	if w and IsValid(vm) and vm:ViewModelIndex() == 1 then w = w.left end
	if w and w.hasV and w.covers and w.covers.v then render.SetBlend(0) end
end)
-- SCK drawn the viewmodel way on an entity's own model (SCKModel: thrown grenades). SCK draws
-- nothing without an owner (the thrower); the parts hang on the entity's own bones.
local sck_model
local function wrap_model(self, tab, preview)
	if preview or self:IsWeapon() or tab ~= self.WElements then return sck_model(self, tab, preview) end
	same_frame(self, tab, "v")
	if shot_mode and shot_mode.mode == "ids" then return draw_ids(sck_model, self, tab, preview) end
	local w = baked_for(self)
	if not (w and w.hasV) or not IsValid(self:GetOwner()) then return sck_model(self, tab, preview) end
	local drawn = draw_baked(self, "SCKBakeV", w, tab, self, false, nil, "v", RENDERGROUP_OPAQUE)
	if drawn == false then return sck_model(self, tab, preview) end
	return draw_rest(sck_model, hide_baked(tab, w.keepSet.v), self, tab, preview)
end

-- A private copy of classic SCK an entity carries (ENT:RenderModels(blend, colour), e.g. in a
-- projectile's cl_animations.lua): the same math on its own bones, wrapped per class.
local PART_ID_MATERIAL = Material("models/debug/debugwhite")
local function wrap_render_models(original)
	return function(self, ble, cmod, ...)
		if cmod then return original(self, ble, cmod, ...) end
		same_frame(self, self.WElements, "w")
		if shot_mode and shot_mode.mode == "ids" then
			-- Flat part colours: the copy sets each part's colour itself, so only the material and
			-- lighting are set around it.
			render.ModelMaterialOverride(PART_ID_MATERIAL)
			render.SuppressEngineLighting(true)
			local ok, err = pcall(draw_ids, original, self, ble, cmod, ...)
			render.SuppressEngineLighting(false)
			render.ModelMaterialOverride()
			if not ok then error(err) end
			return
		end
		local w = baked_for(self)
		if not (w and w.hasW) then return original(self, ble, cmod, ...) end
		local drawn = draw_baked(self, "SCKBakeW", w, self.WElements, self, false, "ValveBiped.Bip01_R_Hand", "w", RENDERGROUP_OPAQUE)
		if drawn == false then return original(self, ble, cmod, ...) end
		return draw_rest(original, hide_baked(self.WElements, w.keepSet.w), self, ble, cmod, ...)
	end
end

-- The stock SWEP Construction Kit (github.com/MagicSwap/SWEP_Construction_Kit): every weapon carries
-- its own copy of the draw code, SWEP:ViewModelDrawn and SWEP:DrawWorldModel over its VElements and
-- WElements. Each class that defines them gets them wrapped the same way as the shared ones; a class
-- inheriting them from its base goes through the base's wrapper. The originals stay on the class.
local function wrap_stock_weapons()
	local n = 0
	for _, swep in ipairs(weapons.GetList()) do
		local t = weapons.GetStored(swep.ClassName)
		if not t then continue end
		local view, world = rawget(t, "ViewModelDrawn"), rawget(t, "DrawWorldModel")
		if isfunction(view) and not rawget(t, "SCKBAKE_StockView") then
			t.SCKBAKE_StockView = view
			t.ViewModelDrawn = function(self) return wrap_view(self, false, false) end
			n = n + 1
		end
		if isfunction(world) and not rawget(t, "SCKBAKE_StockWorld") then
			t.SCKBAKE_StockWorld = world
			t.DrawWorldModel = function(self) return wrap_world(self, nil) end
			n = n + 1
		end
	end
	return n
end

hook.Add("Initialize", "sck_bake", function()
	sck_view, sck_world, sck_model = meta.SCKViewModel, meta.SCKWorldModel, meta.SCKModel
	if sck_view and sck_world then
		-- Zombie Survival's own SCK: one shared copy of the draw code for every weapon.
		meta.SCKViewModel, meta.SCKWorldModel = wrap_view, wrap_world
		if sck_model then meta.SCKModel = wrap_model end
	else
		stock_sck = true
		sck_view = function(self)
			local f = self.SCKBAKE_StockView
			if f then return f(self) end
		end
		sck_world = function(self)
			local f = self.SCKBAKE_StockWorld
			if f then return f(self) elseif self.DrawModel then self:DrawModel() end
		end
		say("NOTE stock SCK: each weapon's own ViewModelDrawn/DrawWorldModel wrapped (", wrap_stock_weapons(), " draw functions)")
	end
	for class in pairs(scripted_ents.GetList()) do
		local stored = scripted_ents.GetStored(class)
		local t = stored and stored.t
		if t and isfunction(rawget(t, "RenderModels")) and istable(t.WElements) then
			t.RenderModels = wrap_render_models(t.RenderModels)
		end
	end
end)

-- Weapons registered after Initialize (some gamemodes and addons) get wrapped once the map is up.
hook.Add("InitPostEntity", "sck_bake_stock", function()
	if not stock_sck then return end
	local n = wrap_stock_weapons()
	if n > 0 then say("NOTE stock SCK: ", n, " more draw functions wrapped") end
end)

-- Switches a weapon class between its SCK and baked look (the render-time test: baked weapons get
-- the left-over table, so SCK doesn't even create models for the baked parts, like the real feature).
local original = {}
function SCKBAKE_Apply(class, mode)
	local stored, merged, w = weapons.GetStored(class), weapons.Get(class), BY_CLASS[class]
	if not stored or not w then say("FAIL unknown weapon ", class) return end
	if not original[class] then
		local akimbo = istable(merged.VElementsL) and next(merged.VElementsL) and istable(merged.VElementsR) and merged.VElementsR
		original[class] = {own = {VElements = stored.VElements or false, WElements = stored.WElements or false,
			VElementsL = stored.VElementsL or false, VElementsR = stored.VElementsR or false, DrawWorldModel = stored.DrawWorldModel or false},
			DrawWorldModel = merged.DrawWorldModel, V = merged.VElements or {}, W = merged.WElements or {},
			L = akimbo and merged.VElementsL or nil, R = akimbo or nil}
		-- The full SCK tables: the baked model's bones are placed from them.
		w.allV, w.allW = original[class].R or original[class].V, original[class].W
		if w.left then w.left.allV = original[class].L end
	end
	local o = original[class]
	for k, v in pairs(o.own) do stored[k] = v or nil end
	-- Time spent drawing other players' guns, per frame (the render-time test reads it).
	if JOB.mode ~= "runtime" then
		stored.DrawWorldModel = function(self, ...)
			local t0 = SysTime()
			o.DrawWorldModel(self, ...)
			SCKBAKE_GunTime = (SCKBAKE_GunTime or 0) + SysTime() - t0
		end
	end
	SCKBAKE_Baked[class] = nil
	if mode == "baked" then
		if o.L then
			stored.VElementsR = w.hasV and left_over(o.R, w.keep.v) or o.R
			stored.VElementsL = w.left and w.left.hasV and left_over(o.L, w.left.keep.v) or o.L
		else
			stored.VElements = w.hasV and left_over(o.V, w.keep.v) or o.V
		end
		stored.WElements = w.hasW and left_over(o.W, w.keep.w) or o.W
		SCKBAKE_Baked[class] = w
	end
end

hook.Add("EntityRemoved", "sck_bake", function(ent)
	for _, m in ipairs(ent.SCKBakeModels or {}) do
		for _, p in pairs(IsValid(m) and m.SCKProxies or {}) do
			if IsValid(p) then p:Remove() end
		end
		if IsValid(m) then m:Remove() end
	end
end)

-- Installed: every class whose look passed the test is drawn baked (a rejected look stays SCK).
-- After the stock weapons' draw functions are wrapped, which also happens on InitPostEntity.
if JOB.mode == "runtime" then
	hook.Add("InitPostEntity", "sck_bake_runtime", function()
		timer.Simple(0, function()
			local count = 0
			for class, map in pairs(MANIFEST.classes or {}) do
				local group = MANIFEST.groups and MANIFEST.groups[map.group]
				local look = group and group.looks[map.look + 1]
				-- (Recorded looks of capture points, class.type, are drawn by the play mode only.)
				local w = look and not (MANIFEST.rejected or {})[look.id] and not string.find(class, ".", 1, true)
					and add_weapon(class, class)
				-- Full SCK tables (baked_for hides the baked parts per draw), so whenever the baked
				-- model can't be drawn (weapon code changed a part it took as fixed), SCK draws all of it.
				if w then
					if weapons.GetStored(class) then SCKBAKE_Apply(class, "sck") end
					SCKBAKE_Baked[class] = w
					count = count + 1
				end
			end
			say("RUNTIME ", count, " classes drawn baked")
		end)
	end)
	return
end

-- Screenshots: level view, and a fixed third-person camera for the world model.
file.CreateDir("sck_bake/shots")
local third, perf
-- SortedPairs, for tables whose parts weapon code names with numbers beside strings (the Heavy
-- Assault Gear's): GMod's errors comparing the two.
local function sorted_parts(t)
	local keys = table.GetKeys(t)
	table.sort(keys, function(a, b) return tostring(a) < tostring(b) end)
	local i = 0
	return function()
		i = i + 1
		if keys[i] ~= nil then return keys[i], t[keys[i]] end
	end
end
if JOB.mode == "test" then
	hook.Add("CreateMove", "sck_bake", function(cmd)
		cmd:SetViewAngles(Angle(0, cmd:GetViewAngles().y, 0))
	end)
	-- The body faces where the player looks. Gamemodes without their own model turning (Sandbox)
	-- leave a standing player's body facing the way it spawned after the test turns the view, and the
	-- third-person shot then shows the player's back.
	hook.Add("UpdateAnimation", "sck_bake", function(pl)
		pl:SetRenderAngles(Angle(0, pl:EyeAngles().y, 0))
	end)
end
-- Aimed at the bone the weapon's world parts hang on (the right hand for most guns), from further
-- away for a bigger player (boss zombies), so the parts fill the shot alike.
local function third_target(pl)
	local wep, bone = pl:GetActiveWeapon(), nil
	if IsValid(wep) then
		for _, el in sorted_parts(wep.WElements or {}) do
			if istable(el) and (el.rel or "") == "" and (el.bone or "") ~= "" then
				bone = pl:LookupBone(el.bone)
				if bone then break end
			end
		end
	end
	bone = bone or pl:LookupBone("ValveBiped.Bip01_R_Hand")
	return bone and pl:GetBonePosition(bone) or pl:WorldSpaceCenter()
end
-- How far a weapon's world parts reach from where they hang (their offsets along the rel chain plus
-- each model's radius at its size), once per class.
local reach_of, radius_of = {}, {}
local function model_radius(path)
	if radius_of[path] == nil then
		local e = ClientsideModel(path)
		radius_of[path] = IsValid(e) and e:GetModelRadius() or 0
		if IsValid(e) then e:Remove() end
	end
	return radius_of[path]
end
local function parts_reach(wep)
	local class = wep:GetClass()
	if reach_of[class] then return reach_of[class] end
	local elements, far = wep.WElements or {}, 0
	for _, el in pairs(elements) do
		if istable(el) and el.type == "Model" and isstring(el.model) and el.model ~= "" then
			local s = isvector(el.size) and el.size or Vector(1, 1, 1)
			local d, cur, n = 0, el, 0
			while cur and n < 32 do
				d = d + (isvector(cur.pos) and cur.pos:Length() or 0)
				cur, n = (cur.rel or "") ~= "" and part(elements, cur.rel) or nil, n + 1
			end
			far = math.max(far, d + model_radius(el.model) * math.max(math.abs(s.x), math.abs(s.y), math.abs(s.z)))
		end
	end
	reach_of[class] = far
	return far
end
-- An entity's shots ("third", "front"): a camera on the entity from two sides, framing where SCK
-- draws its parts (each prop's place and radius at its size).
local entity_shot, entity_view
local function entity_frame(ent)
	local mins, maxs = ent:GetPos() - Vector(8, 8, 0), ent:GetPos() + Vector(8, 8, 16)
	local function add(p, s)
		-- (A prop SCK hasn't placed, like a see-through anchor part, stays where it was made.)
		if not IsValid(p) or p:GetPos():Distance(ent:GetPos()) > 400 then return end
		local lo, hi = p:GetModelBounds()
		if s then lo, hi = Vector(lo.x * s.x, lo.y * s.y, lo.z * s.z), Vector(hi.x * s.x, hi.y * s.y, hi.z * s.z) end
		lo, hi = p:GetRotatedAABB(lo, hi)
		lo, hi = p:GetPos() + lo, p:GetPos() + hi
		mins = Vector(math.min(mins.x, lo.x), math.min(mins.y, lo.y), math.min(mins.z, lo.z))
		maxs = Vector(math.max(maxs.x, hi.x), math.max(maxs.y, hi.y), math.max(maxs.z, hi.z))
	end
	if istable(ent.WElements) and next(ent.WElements) then
		for _, el in pairs(ent.WElements) do
			if istable(el) and not el.hide then add(el.modelEnt, isvector(el.size) and el.size or Vector(1, 1, 1)) end
		end
	else
		-- Props the entity's code made (its Parts list, named fields), at their render size.
		for _, v in pairs(ent:GetTable()) do
			for _, p in pairs(istable(v) and v or {v}) do
				if isentity(p) and IsValid(p) and p:EntIndex() == -1 and not p:GetNoDraw() then
					local lo, hi = p:GetRenderBounds()
					local mlo, mhi = p:GetModelBounds()
					add(p, Vector((hi.x - lo.x) / math.max(mhi.x - mlo.x, 1e-3), (hi.y - lo.y) / math.max(mhi.y - mlo.y, 1e-3),
						(hi.z - lo.z) / math.max(mhi.z - mlo.z, 1e-3)))
				end
			end
		end
	end
	return (mins + maxs) / 2, (maxs - mins):Length() / 2
end
hook.Add("CalcView", "sck_bake_entity", function()
	local ent = entity_view and entity_shot and Entity(entity_shot.index)
	if not IsValid(ent) then return end
	local center, radius = entity_frame(ent)
	local origin = center + Angle(-25, ent:GetAngles().yaw + (entity_view == "front" and 15 or 60), 0):Forward() * radius * 1.4
	return {origin = origin, angles = (center - origin):Angle(), fov = 60, drawviewer = false}
end)
hook.Add("CalcView", "sck_bake", function(pl, pos, ang, fov)
	if not third or entity_view then return end
	local wep = pl:GetActiveWeapon()
	local scale = math.max(1, (pl:OBBMaxs().z - pl:OBBMins().z) / 72, IsValid(wep) and parts_reach(wep) / 40 or 1)
	local view = (ang:Right() * 38 + ang:Forward() * 14 + Vector(0, 0, 4)) * scale
	return {origin = third_target(pl) + view, angles = (-view):Angle(), fov = 60, drawviewer = true}
end)
hook.Add("ShouldDrawLocalPlayer", "sck_bake", function() if third then return true end end)

net.Receive("sck_bake", function()
	local kind, a, b = net.ReadString(), net.ReadString(), net.ReadString()
	if kind == "shot" then
		third = a:find(".third", 1, true) and true or nil
		entity_view = entity_shot and entity_shot.class == b and a:match("%.([^.]+)$") or nil
		pending = {name = a, class = b, frame = FrameNumber() + 3}
	elseif kind == "entity" then
		entity_shot = {index = tonumber(a) or -1, class = b}
	elseif kind == "skin" then
		local w, wep = BY_TAG[a], LocalPlayer():GetActiveWeapon()
		if w and w.swaps and IsValid(wep) then
			for _, tab in ipairs({wep.VElements or {}, wep.WElements or {}}) do
				for _, el in pairs(tab) do
					local material = string.lower(el.material or ""):gsub("^!", "")
					for _, swap in ipairs(w.swaps) do
						if material ~= "" and material == swap[1]:lower():gsub("^!", "") then el.material = swap[2] end
					end
				end
			end
		end
	elseif kind == "radius" then
		-- The gamemode's draw distance for other players' SCK guns, where it has one (sck_bake.local.lua).
		ext("test_radius", a)
	elseif kind == "restore" then
		-- The player's own setting back, so the test leaves nothing behind.
		ext("test_restore")
	elseif kind == "perf" then
		perf = {name = a, untilT = SysTime() + tonumber(b), total = 0, frame = 0, frames = 0, guns = 0}
	elseif kind == "light" then
		-- The brightest of the server's open spots (light at chest height; very bright counts as bright).
		local best, index = -1, nil
		for i, p in ipairs(util.JSONToTable(a) or {}) do
			local c = render.GetLightColor(Vector(p[1], p[2], p[3] + 50))
			local brightness = math.min(c.x * 0.299 + c.y * 0.587 + c.z * 0.114, 1)
			if brightness > best + 0.02 then best, index = brightness, i end
		end
		if index then
			net.Start("sck_bake") net.WriteString("light") net.WriteString(tostring(index)) net.SendToServer()
		end
	end
end)

-- The frame is drawn again for each look with the very same view, so both screenshots show the
-- same moment: same animation frame, same time for scrolling textures, same ammo.
local function capture(name, view)
	render.RenderView(view)
	local data = render.Capture({format = "png", x = 0, y = 0, w = ScrW(), h = ScrH()})
	if data then file.Write("sck_bake/shots/" .. name .. ".png", data) end
	return data ~= nil
end
-- A third redraw of the same frame for the per-part check: SCK with every part in one flat colour of
-- its own (a white material, lighting off), so the tool can tell which part each pixel that differs
-- from the bake belongs to. Colours have one channel at 255, so the engine's tone scale can't mix
-- them up; more parts than colours take more redraws (the others black).
local ID_COLORS = {}
for _, r in ipairs({0, 64, 128, 192, 255}) do
	for _, g in ipairs({0, 64, 128, 192, 255}) do
		for _, b in ipairs({0, 64, 128, 192, 255}) do
			if (r == 255 or g == 255 or b == 255) and r + g + b < 765 then ID_COLORS[#ID_COLORS + 1] = Color(r, g, b, 255) end
		end
	end
end
local ID_BLACK = Color(0, 0, 0, 255)
local ID_MATERIAL = Material("models/debug/debugwhite")
-- SCK runs these around each part it draws (not around the weapon's own world model).
hook.Add("PreSCKViewModelDraw", "sck_bake_ids", function()
	if shot_mode and shot_mode.mode == "ids" then render.ModelMaterialOverride(ID_MATERIAL) end
end)
hook.Add("PostSCKViewModelDraw", "sck_bake_ids", function()
	if shot_mode and shot_mode.mode == "ids" then render.ModelMaterialOverride() end
end)
-- A part that lets what's behind it show (faded colour, see-through or blended material).
local SEE_FLAGS = 2097152 + 128 + 32  -- $translucent, $additive, $vertexalpha
local function see_through(el)
	if (el.color and el.color.a or 255) < 255 then return true end
	local names = el.material and el.material ~= "" and {el.material} or IsValid(el.modelEnt) and el.modelEnt:GetMaterials() or {}
	for _, name in ipairs(names) do
		local mat = Material(name)
		if mat and not mat:IsError() and bit.band(mat:GetInt("$flags") or 0, SEE_FLAGS) ~= 0 then return true end
	end
	return false
end

-- Parts SCK keeps drawing are hidden: they're the same in both screenshots, so a pixel that differs
-- belongs to the nearest baked part (e.g. a kept pipe z-fighting with a baked part on its surface).
-- Solid parts own their pixels first (see-through parts hidden); a see-through part only gets the
-- pixels no solid part shows through (in later passes, solid parts black).
local function capture_ids(tag, kind, view, wep, w, put_back)
	-- View and world parts both: a zombie class's own body can show in its first-person shots.
	local tables = {{"w", wep.WElements, w.keepSet.w}}
	if not wep:IsWeapon() then
		-- An entity's own table: baked as view parts when drawn the viewmodel way (SCKModel).
		if w.hasV then tables = {{"v", wep.WElements, w.keepSet.v}} end
	elseif wep.VElementsL and wep.VElementsR then
		tables[2] = {"v", wep.VElementsR, w.keepSet.v}
		tables[3] = {"l", wep.VElementsL, w.left and w.left.keepSet.v or {}}
	else
		tables[2] = {"v", wep.VElements, w.keepSet.v}
	end
	local solid, seen, kept = {}, {}, {}
	for _, t in ipairs(tables) do
		for name, el in sorted_parts(t[2] or {}) do
			if el.type == "Model" and t[3][tostring(name)] then
				kept[el] = true
			elseif el.type == "Model" then
				local list = see_through(el) and seen or solid
				list[#list + 1] = {t[1], name, el}
			end
		end
	end
	local passes = {}
	for i = 1, #solid, #ID_COLORS do passes[#passes + 1] = {set = solid, from = i} end
	for i = 1, #seen, #ID_COLORS do passes[#passes + 1] = {set = seen, from = i} end
	local index = {}
	for n, pass in ipairs(passes) do
		local list, colors, hide = {}, {}, table.Copy(kept)
		for _, set in ipairs({solid, seen}) do
			for i, p in ipairs(set) do
				local mine = set == pass.set and i >= pass.from and i < pass.from + #ID_COLORS
				if mine then
					local c = ID_COLORS[i - pass.from + 1]
					colors[p[3]] = c
					list[#list + 1] = {p[1], p[2], c.r, c.g, c.b}
				elseif set == seen and pass.set == solid then
					hide[p[3]] = true
				else
					colors[p[3]] = ID_BLACK
				end
			end
		end
		index[n] = list
		-- (Put on by draw_ids, right as SCK draws: weapon code may set colours earlier in the frame.)
		if put_back then put_back() end
		shot_mode = {mode = "ids", colors = colors, hide = hide}
		local ok, err = pcall(capture, tag .. ".ids" .. n .. "." .. kind, view)
		shot_mode = nil
		if not ok then say("FAIL part colours ", tag, ".", kind, " ", err) break end
	end
	if #passes == 0 then return end
	file.Write("sck_bake/shots/" .. tag .. ".ids." .. kind .. ".json", util.TableToJSON(index))
end
-- Weapon code that keeps a state machine in its draw calls (ZS's ProcessCurrentAnimation steps a
-- melee weapon's animation table and bone poses in every PreDrawViewModel) takes each redraw of the
-- frame for the next frame. Its plain values and the viewmodel's bone manipulations are put back
-- before each redraw, so all of them see the frame as the first did. (In game the baked model is the
-- one draw of the frame.)
-- Values inside its tables too, two levels down (PerformAnimation lerps each
-- ViewModelBoneMods[bone].pos and .angle a step further on every draw); the SCK part tables
-- themselves are same_frame's.
local SCK_TABLES = {VElements = true, WElements = true, VElementsL = true, VElementsR = true}
local function value_copy(v)
	if isvector(v) then return Vector(v) end
	if isangle(v) then return Angle(v) end
	local t = type(v)
	if t == "number" or t == "string" or t == "boolean" then return v end
end
local function snapshot(t, depth)
	local out = {}
	for k, v in pairs(t) do
		local c = value_copy(v)
		if c ~= nil then
			out[k] = {c}
		elseif depth > 0 and istable(v) and not IsValid(v) then
			out[k] = {nil, snapshot(v, depth - 1), v}
		end
	end
	return out
end
local function restore(t, snap)
	for k, s in pairs(snap) do
		if s[3] then
			if t[k] ~= s[3] then t[k] = s[3] end
			restore(s[3], s[2])
		else
			local v = s[1]
			t[k] = isvector(v) and Vector(v) or isangle(v) and Angle(v) or v
		end
	end
end
local function draw_state(wep)
	local owner = wep:GetOwner()
	local vm = IsValid(owner) and owner.GetViewModel and owner:GetViewModel() or nil
	local plain, nested, bones = {}, {}, {}
	for k, v in pairs(wep:GetTable()) do
		local t = type(v)
		if t == "number" or t == "string" or t == "boolean" or t == "table" then plain[k] = v end
		if t == "table" and not SCK_TABLES[k] then nested[k] = snapshot(v, 1) end
	end
	if IsValid(vm) then
		for i = 0, vm:GetBoneCount() - 1 do
			bones[i] = {vm:GetManipulateBonePosition(i), vm:GetManipulateBoneAngles(i), vm:GetManipulateBoneScale(i)}
		end
	end
	return function()
		if not IsValid(wep) then return end
		local tbl = wep:GetTable()
		for k, v in pairs(plain) do tbl[k] = v end
		for k, snap in pairs(nested) do
			if istable(tbl[k]) then restore(tbl[k], snap) end
		end
		if IsValid(vm) then
			for i, b in pairs(bones) do
				vm:ManipulateBonePosition(i, b[1])
				vm:ManipulateBoneAngles(i, b[2])
				vm:ManipulateBoneScale(i, b[3])
			end
		end
	end
end

-- A recorded look (props an entity's code builds, a capture point): each prop by the path the
-- recording named it in the entity's table (Parts.3, CModel), and the parts as a table for the
-- baked draw (from the bake's own record of them: model, material, colour, anchor).
local function prop_at(ent, path)
	local v = ent:GetTable()
	for key in string.gmatch(path, "[^.]+") do
		if not istable(v) then return end
		local nv = v[key]
		if nv == nil then nv = v[tonumber(key) or key] end
		v = nv
	end
	return isentity(v) and IsValid(v) and v or nil
end
local function prop_elements(w)
	if not w.propElements then
		-- The recorded table the bake kept (propTable): where each prop sits, its size and look.
		w.propElements = {}
		for name, c in pairs(w.propTable or {}) do
			local col, p, a, s = c.color or {255, 255, 255, 255}, c.pos or {0, 0, 0}, c.angle or {0, 0, 0}, c.size or {1, 1, 1}
			w.propElements[name] = {type = "Model", model = c.model, material = c.material, skin = c.skin, rel = c.rel or "",
				bone = c.bone, pos = Vector(p[1], p[2], p[3]), angle = Angle(a[1], a[2], a[3]), size = Vector(s[1], s[2], s[3]),
				color = Color(col[1], col[2], col[3], col[4] or 255)}
		end
	end
	return w.propElements
end
-- The baked props hidden and the baked model drawn in their place, for one redraw.
local function with_props_baked(ent, w, fn)
	local hidden = {}
	for name in pairs(w.parts.w) do
		local p = prop_at(ent, name)
		if p and not p:GetNoDraw() then
			p:SetNoDraw(true)
			hidden[#hidden + 1] = p
		end
	end
	hook.Add("PostDrawOpaqueRenderables", "sck_bake_props", function(depth, sky)
		if depth or sky or not IsValid(ent) then return end
		draw_baked(ent, "SCKBakeW", w, prop_elements(w), ent, false, nil, "w", RENDERGROUP_OPAQUE)
	end)
	local ok, err = pcall(fn)
	hook.Remove("PostDrawOpaqueRenderables", "sck_bake_props")
	for _, p in ipairs(hidden) do p:SetNoDraw(false) end
	if not ok then error(err) end
end
-- The part-colour redraw for a recorded look: each baked prop flat in its colour, lighting off.
local function prop_ids(tag, kind, view, ent, w)
	local names = {}
	for name in sorted_parts(w.parts.w) do
		if prop_at(ent, name) then names[#names + 1] = name end
	end
	local index = {}
	for n = 1, math.ceil(#names / #ID_COLORS) do
		local list, set, first = {}, {}, (n - 1) * #ID_COLORS
		for i, name in ipairs(names) do
			local c = i > first and i <= first + #ID_COLORS and ID_COLORS[i - first] or ID_BLACK
			if c ~= ID_BLACK then list[#list + 1] = {"w", name, c.r, c.g, c.b} end
			local p = prop_at(ent, name)
			set[p] = p.RenderOverride or false
			p.RenderOverride = function(self)
				render.SuppressEngineLighting(true)
				render.ModelMaterialOverride(ID_MATERIAL)
				render.SetColorModulation(c.r / 255, c.g / 255, c.b / 255)
				self:DrawModel()
				render.SetColorModulation(1, 1, 1)
				render.ModelMaterialOverride()
				render.SuppressEngineLighting(false)
			end
		end
		index[n] = list
		local ok, err = pcall(capture, tag .. ".ids" .. n .. "." .. kind, view)
		for p, before in pairs(set) do if IsValid(p) then p.RenderOverride = before or nil end end
		if not ok then say("FAIL part colours ", tag, ".", kind, " ", err) break end
	end
	if #names > 0 then file.Write("sck_bake/shots/" .. tag .. ".ids." .. kind .. ".json", util.TableToJSON(index)) end
end

-- An entity's shot: the same three draws of one frame (SCK, baked, SCK again) and the part-colour
-- redraw, with the entity as the thing drawing SCK.
local function take_entity_shot(shot, ent, view, tag, kind, w)
	view.drawviewmodel = false
	if w and not (istable(ent.WElements) and next(ent.WElements)) then
		-- A recorded look: no SCK table, the entity's code draws its props.
		local data = render.Capture({format = "png", x = 0, y = 0, w = ScrW(), h = ScrH()})
		if data then file.Write("sck_bake/shots/" .. tag .. ".frame." .. kind .. ".png", data) end
		for _, m in ipairs({"sck", "baked", "sck2"}) do
			math.randomseed(1)
			local ok, err = pcall(function()
				if m == "baked" then return with_props_baked(ent, w, function() capture(tag .. ".baked." .. kind, view) end) end
				return capture(tag .. "." .. m .. "." .. kind, view)
			end)
			if not ok then say("FAIL shot ", shot.name, " ", err) end
		end
		math.randomseed(SysTime() * 1000)
		prop_ids(tag, kind, view, ent, w)
		return
	end
	local data = render.Capture({format = "png", x = 0, y = 0, w = ScrW(), h = ScrH()})
	if data then file.Write("sck_bake/shots/" .. tag .. ".frame." .. kind .. ".png", data) end
	local put_back = draw_state(ent)
	local props = {}
	for _, el in pairs(ent.WElements or {}) do
		if istable(el) and IsValid(el.modelEnt) then props[el.modelEnt] = true end
	end
	local invalidate = FindMetaTable("Entity").InvalidateBoneCache
	for _, m in ipairs({"sck", "baked", "sck2"}) do
		put_back()
		for p in pairs(props) do if IsValid(p) then invalidate(p) end end
		shot_mode = {mode = m == "sck2" and "sck" or m, w = w}
		math.randomseed(1)
		local ok, err = pcall(capture, tag .. "." .. m .. "." .. kind, view)
		shot_mode = nil
		if not ok then say("FAIL shot ", shot.name, " ", err) end
	end
	math.randomseed(SysTime() * 1000)
	if w then capture_ids(tag, kind, view, ent, w, put_back) end
	put_back()
end

local function take_shot(shot)
	local setup = render.GetViewSetup and render.GetViewSetup()
	if not setup then say("FAIL render.GetViewSetup is missing in this game version") return end
	local view = {origin = setup.origin, angles = setup.angles, fov = setup.fov, fovviewmodel = setup.fovviewmodel,
		x = 0, y = 0, w = ScrW(), h = ScrH(), drawviewmodel = not shot.third, drawhud = false}
	local tag, kind = shot.name:match("^(.-)%.([^.]+)$")
	local w = BY_TAG[tag] or BY_CLASS[shot.class]
	local subject = entity_shot and entity_shot.class == shot.class and Entity(entity_shot.index)
	if IsValid(subject) then return take_entity_shot(shot, subject, view, tag, kind, w) end
	if subject ~= nil then
		say("SKIP ", shot.name, ": the entity isn't on this client (the server doesn't send it to this player)")
		return
	end
	-- Weapon code can swap the weapon for another (an attack that turns it into a thrown version):
	-- a shot of another weapon says nothing about this one's bake.
	local held = LocalPlayer():GetActiveWeapon()
	if not IsValid(held) or held:GetClass() ~= shot.class then
		say("SKIP ", shot.name, ": the player holds ", IsValid(held) and held:GetClass() or "nothing", ", not ", shot.class)
		return
	end
	-- The test hands over one weapon; another one means weapon code is swapping it for something else
	-- (the tested weapon can't strip itself during the test, see the server), so the viewmodel is on
	-- its way to the other one.
	for _, other in ipairs(LocalPlayer():GetWeapons()) do
		if IsValid(other) and other ~= held then
			say("SKIP ", shot.name, ": weapon code gave the player ", other:GetClass(), " too (swapping the weapon)")
			return
		end
	end
	-- The frame as the player saw it (with the HUD), to show the redraw matches the game.
	if kind == "idle" or kind == "third" then
		local data = render.Capture({format = "png", x = 0, y = 0, w = ScrW(), h = ScrH()})
		if data then file.Write("sck_bake/shots/" .. tag .. ".frame." .. kind .. ".png", data) end
	end
	shot_frame = w and w.anyMoving and {class = shot.class, v = 0, w = 0, l = 0} or nil
	local wep = LocalPlayer():GetActiveWeapon()
	if shot_frame and IsValid(wep) then
		for i = 1, #w.pieces do
			for _, key in ipairs({"SCKBakeV", "SCKBakeW"}) do
				if IsValid(wep[key .. i]) then wep[key .. i].SCKPlaced = nil end
			end
		end
	end
	local put_back = IsValid(wep) and draw_state(wep) or function() end
	-- SCK a second time after the baked draw: what differs between the two SCK draws of the same frame
	-- (an effect only the frame's first redraw shows) isn't the bake's doing (compare_shots).
	-- Weapon code that sets the viewmodel's animation in its draw hooks throws away the bone cache
	-- (the Hammer's miss swing: SetCycle, InvalidateBoneCache in PreDrawViewModel). In game that runs
	-- once before the frame's one draw; in a redraw of the same frame the time is the same, and
	-- throwing the cache away there leaves the rest of that redraw without the frame's pose.
	local entity_meta = FindMetaTable("Entity")
	local invalidate = entity_meta.InvalidateBoneCache
	local vm = LocalPlayer():GetViewModel()
	entity_meta.InvalidateBoneCache = function(ent, ...)
		if ent == vm then return end
		return invalidate(ent, ...)
	end
	-- Each draw gets the same random numbers: effects weapon code randomizes on every draw (lightning
	-- strings) then come out the same, and only the bake differs. VectorRand and AngleRand
	-- use the engine's own random numbers, so they're seeded Lua ones meanwhile.
	local vector_rand, angle_rand = VectorRand, AngleRand
	VectorRand = function(min, max)
		min, max = min or -1, max or 1
		return Vector(math.Rand(min, max), math.Rand(min, max), math.Rand(min, max))
	end
	AngleRand = function(min, max)
		min, max = min or -90, max or 90
		return Angle(math.Rand(min, max), math.Rand(min * 2, max * 2), math.Rand(min * 2, max * 2))
	end
	-- SCK's world props drawn where SCK puts them in this draw: a prop's transform can be set up
	-- earlier in the frame, from where SCK had put it before, and the redraw would draw it there
	-- (measured: a held world model off by up to a few pixels, more the faster the hand moves; one
	-- weapon's third person 0.1-1.8% from run to run, 0.005-0.045% this way). The baked model is placed
	-- when drawn. Not in first person: there it made no difference (measured, three weapons).
	local props = {}
	if IsValid(wep) and shot.third then
		for _, t in ipairs({wep.WElements or {}}) do
			for _, el in pairs(t) do
				if istable(el) and IsValid(el.modelEnt) then props[el.modelEnt] = true end
			end
		end
	end
	for _, m in ipairs({"sck", "baked", "sck2"}) do
		put_back()
		for ent in pairs(props) do if IsValid(ent) then invalidate(ent) end end
		shot_mode = {mode = m == "sck2" and "sck" or m, w = w}
		math.randomseed(1)
		local ok, err = pcall(capture, tag .. "." .. m .. "." .. kind, view)
		shot_mode = nil
		if not ok then say("FAIL shot ", shot.name, " ", err) end
	end
	VectorRand, AngleRand = vector_rand, angle_rand
	entity_meta.InvalidateBoneCache = invalidate
	math.randomseed(SysTime() * 1000)
	if IsValid(wep) and w then capture_ids(tag, kind, view, wep, w, put_back) end
	put_back()
	if IsValid(wep) and w then
		-- How the bonemerged parts' bones were placed: copied from the skeleton, following their
		-- parent, or at the part's own frame (bones the skeleton lacks).
		for i = 1, #w.pieces do
			local m = wep[(shot.third and "SCKBakeW" or "SCKBakeV") .. i]
			if IsValid(m) and m.SCKMerge then
				local count, frame = {copied = 0, parent = 0, frame = 0, proxy = 0}, {}
				for name, how in pairs(m.SCKMerge) do
					count[how] = count[how] + 1
					if how == "frame" then frame[#frame + 1] = name end
				end
				say("MERGE ", shot.name, " copied ", count.copied, " parent ", count.parent, " proxy ", count.proxy, " frame ", count.frame, " ", table.concat(frame, ","))
				m.SCKMerge = nil
			end
		end
	end
	if shot_frame and IsValid(wep) then
		-- Where SCK put each moving part (its prop, from the SCK redraw) against the baked bone.
		local mode, key = shot.third and "w" or "v", shot.third and "SCKBakeW" or "SCKBakeV"
		local elements = shot.third and wep.WElements or (wep.VElementsL and wep.VElementsR or wep.VElements)
		local placed = {}
		for i = 1, #w.pieces do
			local m = wep[key .. i]
			for name, p in pairs(IsValid(m) and m.SCKPlaced or {}) do placed[name] = p end
		end
		local off = {}
		for name in pairs(w.check[mode] or {}) do
			local el, p = elements and part(elements, name), placed[name]
			local ent = el and el.modelEnt
			if p and IsValid(ent) then
				local a1, a2 = ent:GetAngles(), p.ang
				local dang = math.max(math.abs(math.AngleDifference(a1.p, a2.p)), math.abs(math.AngleDifference(a1.y, a2.y)),
					math.abs(math.AngleDifference(a1.r, a2.r)))
				local sx, sy, sz = ent._sck_scale_x or 1, ent._sck_scale_y or 1, ent._sck_scale_z or 1
				local dsize = math.max(math.abs(sx - p.size[1]), math.abs(sy - p.size[2]), math.abs(sz - p.size[3]))
				local dpos = ent:GetPos():Distance(p.pos)
				if dpos > 0.01 or dang > 0.05 or dsize > 0.0005 then
					off[#off + 1] = string.format("%s pos %.3f ang %.2f size sck %.3f %.3f %.3f baked %.3f %.3f %.3f", name, dpos, dang,
						sx, sy, sz, p.size[1], p.size[2], p.size[3])
				end
			end
		end
		say("DRAWS ", shot.name, " view ", shot_frame.v, " world ", shot_frame.w, " parts off: ", #off)
		for _, line in ipairs(off) do say("  OFF ", line) end
	end
	shot_frame = nil
end

-- CPU time per frame: the whole render (PreRender -> PostRender), and the part spent drawing guns.
local frame_start
hook.Add("PreRender", "sck_bake", function() frame_start = SysTime() SCKBAKE_GunTime = 0 end)
hook.Add("PostRender", "sck_bake", function()
	if perf and frame_start then
		perf.frame, perf.frames = perf.frame + (SysTime() - frame_start), perf.frames + 1
		perf.guns = perf.guns + (SCKBAKE_GunTime or 0)
		if SysTime() > perf.untilT then
			local guns = 0
			for _, ent in ipairs(ents.FindByClass(PERF and PERF.class or "")) do
				if IsValid(ent:GetOwner()) and ent:GetOwner():IsBot() then guns = guns + 1 end
			end
			say(string.format("PERF %s %.3f %.3f %d %d", perf.name, perf.guns / math.max(1, perf.frames) * 1000,
				perf.frame / math.max(1, perf.frames) * 1000, perf.frames, guns))
			perf = nil
		end
	end
	if not pending or FrameNumber() < pending.frame then return end
	-- The server handed the weapon over, but now and then it reaches this client late (a zombie class
	-- held it all along on the server while the client still had nothing): the shot waits for it, up
	-- to two seconds. SCK and baked are still drawn in the same frame.
	if pending.class ~= "" and not entity_view then
		local held = LocalPlayer():GetActiveWeapon()
		pending.waited = pending.waited or RealTime()
		if not (IsValid(held) and held:GetClass() == pending.class) and RealTime() - pending.waited < 2 then return end
	end
	local shot = pending
	pending = nil
	shot.third = third
	if shot.class ~= "" then
		take_shot(shot)
	else
		local data = render.Capture({format = "png", x = 0, y = 0, w = ScrW(), h = ScrH()})
		if data then file.Write("sck_bake/shots/" .. shot.name .. ".png", data) end
	end
	third, entity_view = nil, nil
end)

----------------------------------------------------------------------------------------------------
-- Play: everything in the result drawn baked, to look around in (sck_bake.bat play)
----------------------------------------------------------------------------------------------------
if JOB.mode ~= "play" then return end

local play_baked = true
-- A typed entity's recorded look: <class>.<type> (sck_bake.local.lua).
local function recorded_class(ent)
	return ext("recorded_class", ent)
end
local function apply_all()
	local count = 0
	for class, map in pairs(MANIFEST.classes or {}) do
		-- Only looks that passed the test: a rejected one stays SCK.
		local group = MANIFEST.groups and MANIFEST.groups[map.group]
		local look = group and group.looks[map.look + 1]
		local w = look and not (MANIFEST.rejected or {})[look.id] and add_weapon(class, class)
		if w then
			-- Full SCK tables (baked_for): the baked parts are hidden from SCK as it draws.
			if weapons.GetStored(class) then SCKBAKE_Apply(class, "sck") end
			SCKBAKE_Looks[class] = w
			SCKBAKE_Baked[class] = play_baked and w or nil
			count = count + 1
		end
	end
	return count
end
hook.Add("InitPostEntity", "sck_bake_play", function()
	-- The gamemode's own setup for looking around (sck_bake.local.lua), e.g. other players' guns
	-- drawn at any distance, cosmetics that cover the guns off.
	ext("play_setup")
	timer.Simple(1, function()
		say("PLAY ", apply_all(), " classes drawn baked")
		chat.AddText(Color(120, 200, 255), "[sck_bake] ", color_white, "Everything baked is drawn baked. Console: bake_give <weapon class>, "
			.. "bake_zombie <class name>, bake_entity <entity class>, bake_compare (baked/SCK), bake_list, "
			.. "bake_side [weapon or zombie class] (SCK left, baked right; bake_side off)")
	end)
end)
-- Console lines from data/sck_bake/play_cmd.txt, one run a second ("shot" saves the screen to
-- data/sck_bake/play_shot.jpg, "look pitch yaw" turns the view), so scripts can drive the window
-- without the keyboard.
local want_shot = false
timer.Create("sck_bake_play_cmd", 1, 0, function()
	local path = "sck_bake/play_cmd.txt"
	local text = file.Read(path, "DATA")
	if not text or not IsValid(LocalPlayer()) then return end
	file.Delete(path)
	for line in string.gmatch(text, "[^\r\n]+") do
		local pitch, yaw = line:match("^look (%S+) (%S+)$")
		if line == "shot" then
			want_shot = true
		elseif pitch then
			LocalPlayer():SetEyeAngles(Angle(tonumber(pitch) or 0, tonumber(yaw) or 0, 0))
		else
			LocalPlayer():ConCommand(line)
		end
	end
end)
hook.Add("PostRender", "sck_bake_play_shot", function()
	if not want_shot then return end
	want_shot = false
	local data = render.Capture({format = "jpg", quality = 90, x = 0, y = 0, w = ScrW(), h = ScrH()})
	if data then file.Write("sck_bake/play_shot.jpg", data) end
end)
-- bake_bones <bone name pattern>: where the side bots' matching bones are drawn this frame (position
-- and scale), for checking code that moves bones (a class folding an arm away).
concommand.Add("bake_bones", function(_, _, args)
	local pattern = string.lower(args[1] or "")
	for _, pl in ipairs(player.GetBots()) do
		if pl:GetNWString("sckbake_side", "") ~= "" then
			MsgN("[SCKBAKE] BONES ", pl:Nick(), " ", pl:GetModel())
			for i = 0, pl:GetBoneCount() - 1 do
				local name = pl:GetBoneName(i)
				local m = name and string.find(string.lower(name), pattern, 1, true) and pl:GetBoneMatrix(i)
				if m then
					-- In the bot's own frame (its position and facing), so two bots compare directly.
					local p, a = WorldToLocal(m:GetTranslation(), m:GetAngles(), pl:GetPos(), Angle(0, pl:GetAngles().y, 0))
					MsgN(string.format("[SCKBAKE]   %s %.2f %.2f %.2f ang %.1f %.1f %.1f scale %.3f", name, p.x, p.y, p.z,
						a.p, a.y, a.r, m:GetScale().x))
				end
			end
		end
	end
end)
-- bake_bone_rel <bone> <parent bone>: a side bot's bone in its parent's frame (model scale taken out),
-- to check a bone a build added (e.g. one a hitbox hangs on) is where the build put it.
concommand.Add("bake_bone_rel", function(_, _, args)
	for _, pl in ipairs(player.GetBots()) do
		local b, p = pl:LookupBone(args[1] or ""), pl:LookupBone(args[2] or "")
		local mb, mp = b and pl:GetBoneMatrix(b), p and pl:GetBoneMatrix(p)
		if mb and mp then
			local pos, ang = WorldToLocal(mb:GetTranslation(), mb:GetAngles(), mp:GetTranslation(), mp:GetAngles())
			pos = pos / pl:GetModelScale()
			MsgN(string.format("[SCKBAKE] REL %s %s in %s: %.3f %.3f %.3f ang %.2f %.2f %.2f", pl:Nick(), args[1], args[2],
				pos.x, pos.y, pos.z, ang.p, ang.y, ang.r))
			for i = 0, (pl:GetHitBoxCount(0) or 0) - 1 do
				if pl:GetHitBoxBone(i, 0) == b then
					local mins, maxs = pl:GetHitBoxBounds(i, 0)
					MsgN(string.format("[SCKBAKE]   hitbox %d bounds %s %s (model scale %.2f)", i, tostring(mins), tostring(maxs), pl:GetModelScale()))
				end
			end
		end
	end
end)
-- bake_dump_poses <count> <seconds between> <file name>: the right side bot's bones in model space,
-- sampled over time as it animates (bake_side walk to have it walk), written to data/sck_bake/<file>.json.
-- For checking a model in real poses offline (which triangles can ever be seen).
concommand.Add("bake_dump_poses", function(_, _, args)
	local bot
	for _, b in ipairs(player.GetBots()) do
		if b:Nick() == "sckside2" then bot = b end
	end
	local count, gap, name = tonumber(args[1]) or 24, tonumber(args[2]) or 0.25, args[3] or "poses_dump"
	if not IsValid(bot) then MsgN("[SCKBAKE] POSES no bot") return end
	local out = {bones = {}, poses = {}, model = bot:GetModel()}
	for i = 0, bot:GetBoneCount() - 1 do out.bones[i + 1] = bot:GetBoneName(i) end
	local taken = 0
	timer.Create("sck_bake_dump_poses", gap, count, function()
		if not IsValid(bot) then return end
		bot:SetupBones()
		local ent = Matrix()
		ent:SetTranslation(bot:GetPos())
		ent:SetAngles(bot:GetRenderAngles())
		local inv = ent:GetInverse()
		local pose = {}
		for i = 0, bot:GetBoneCount() - 1 do
			local m = bot:GetBoneMatrix(i)
			local t = m and (inv * m):ToTable()
			pose[i + 1] = t and {t[1][1], t[1][2], t[1][3], t[1][4], t[2][1], t[2][2], t[2][3], t[2][4], t[3][1], t[3][2], t[3][3], t[3][4]} or false
		end
		out.poses[#out.poses + 1] = pose
		taken = taken + 1
		if taken == count then
			file.Write("sck_bake/" .. name .. ".json", util.TableToJSON(out))
			MsgN("[SCKBAKE] POSES ", count, " written to data/sck_bake/", name, ".json (", out.model, ")")
		end
	end)
end)
-- bake_layer_rel: for each bonemerged world part on the left side bot's weapon (e.g. the old parts from
-- bake_side_ref_parts), every bone of the part as Source really drew it this frame (after any
-- BuildBonePositions callback), in the frame of the bot's bone it follows (same name, or the nearest
-- parent that has one): the exact matrices to build such a layer into a body model with.
concommand.Add("bake_layer_rel", function()
	for _, pl in ipairs(player.GetBots()) do
		local wep = pl:GetNWString("sckbake_side", "") == "sck" and pl:GetActiveWeapon()
		if not IsValid(wep) or not wep.WElements then continue end
		pl:SetupBones()
		for name, el in SortedPairs(wep.WElements) do
			local ent = el.bonemerge and el.modelEnt
			if not IsValid(ent) then continue end
			ent:SetupBones()
			for i = 0, ent:GetBoneCount() - 1 do
				local bone, own = ent:GetBoneName(i), i
				local pb = pl:LookupBone(bone)
				while not pb and own >= 0 do
					own = ent:GetBoneParent(own)
					pb = own >= 0 and pl:LookupBone(ent:GetBoneName(own)) or nil
				end
				local m, mp = ent:GetBoneMatrix(i), pb and pl:GetBoneMatrix(pb)
				if m and mp then
					local rel = mp:GetInverse() * m
					local t = rel:ToTable()
					MsgN(string.format("[SCKBAKE] LAYERREL %s %s %s %s", name, bone, pl:GetBoneName(pb), table.concat({
						t[1][1], t[1][2], t[1][3], t[1][4], t[2][1], t[2][2], t[2][3], t[2][4], t[3][1], t[3][2], t[3][3], t[3][4]}, " ")))
				end
			end
		end
	end
end)
-- bake_bodygroups <model>: the model's bodygroups as the game reads them (each one's submodels, and
-- which is on by default), to know what a clientside copy of it shows.
concommand.Add("bake_bodygroups", function(_, _, args)
	local ent = ClientsideModel(args[1] or "", RENDERGROUP_OTHER)
	if not IsValid(ent) then MsgN("[SCKBAKE] BODYGROUPS can't load ", tostring(args[1])) return end
	for _, bg in ipairs(ent:GetBodyGroups() or {}) do
		MsgN(string.format("[SCKBAKE] BODYGROUP %d %s: on %d of %d, submodels %s", bg.id, bg.name, ent:GetBodygroup(bg.id), bg.num,
			table.concat(bg.submodels or {}, ", ")))
	end
	ent:Remove()
end)
-- bake_merge_rel <model>: that model bonemerged onto the first side bot, and where each of its bones the
-- bot's model lacks really sits, in its parent bone's frame (Source poses those from the merged model's
-- own sequence, not its bind pose). For building a bonemerged layer into a body model.
concommand.Add("bake_merge_rel", function(_, _, args)
	local pl = player.GetBots()[1]
	if not IsValid(pl) or not args[1] then return end
	local ent = ClientsideModel(args[1], RENDERGROUP_OTHER)
	if not IsValid(ent) then MsgN("[SCKBAKE] MERGEREL can't load ", args[1]) return end
	ent:SetPos(pl:GetPos())
	ent:SetParent(pl)
	ent:AddEffects(EF_BONEMERGE)
	timer.Simple(0.2, function()
		if not IsValid(ent) then return end
		if IsValid(pl) then
			ent:SetupBones()
			for i = 0, ent:GetBoneCount() - 1 do
				local name, parent = ent:GetBoneName(i), ent:GetBoneParent(i)
				local m, mp = ent:GetBoneMatrix(i), parent >= 0 and ent:GetBoneMatrix(parent)
				if not pl:LookupBone(name) and m and mp then
					local pos, ang = WorldToLocal(m:GetTranslation(), m:GetAngles(), mp:GetTranslation(), mp:GetAngles())
					MsgN(string.format("[SCKBAKE] MERGEREL %s in %s: %.4f %.4f %.4f ang %.3f %.3f %.3f", name, ent:GetBoneName(parent),
						pos.x, pos.y, pos.z, ang.p, ang.y, ang.r))
				end
			end
		end
		ent:Remove()
	end)
end)
-- bake_model_compare <model a> <model b>: whether a rebuilt model plays like the old one: every sequence
-- (by number: name, activity, length), pose parameter and attachment, and the bone count; prints each
-- difference and a total. For models that take their animations by $includemodel (a class that plays
-- sequences by number needs them all at the same numbers).
concommand.Add("bake_model_compare", function(_, _, args)
	local a, b = ClientsideModel(args[1] or "", RENDERGROUP_OTHER), ClientsideModel(args[2] or "", RENDERGROUP_OTHER)
	if not IsValid(a) or not IsValid(b) then MsgN("[SCKBAKE] COMPARE can't load the models") return end
	local diffs = 0
	local function check(what, x, y)
		if x ~= y then
			diffs = diffs + 1
			MsgN("[SCKBAKE] COMPARE ", what, ": ", tostring(x), " vs ", tostring(y))
		end
	end
	check("sequences", a:GetSequenceCount(), b:GetSequenceCount())
	for i = 0, math.max(a:GetSequenceCount(), b:GetSequenceCount()) - 1 do
		check("sequence " .. i .. " name", a:GetSequenceName(i), b:GetSequenceName(i))
		check("sequence " .. i .. " activity", a:GetSequenceActivity(i), b:GetSequenceActivity(i))
		check("sequence " .. i .. " length", math.Round(a:SequenceDuration(i), 3), math.Round(b:SequenceDuration(i), 3))
	end
	check("pose parameters", a:GetNumPoseParameters(), b:GetNumPoseParameters())
	for i = 0, math.max(a:GetNumPoseParameters(), b:GetNumPoseParameters()) - 1 do
		check("pose parameter " .. i, a:GetPoseParameterName(i), b:GetPoseParameterName(i))
	end
	local att_a, att_b = a:GetAttachments() or {}, b:GetAttachments() or {}
	check("attachments", #att_a, #att_b)
	for i = 1, math.max(#att_a, #att_b) do
		check("attachment " .. i, att_a[i] and att_a[i].name, att_b[i] and att_b[i].name)
	end
	check("bones", a:GetBoneCount(), b:GetBoneCount())
	MsgN("[SCKBAKE] COMPARE ", args[1], " vs ", args[2], ": ", diffs, " differences (", a:GetSequenceCount(), " sequences)")
	a:Remove()
	b:Remove()
end)
-- bake_show_verts <bone name pattern>: draws the side bots' vertices the matching bones carry as green
-- dots (bone matrix times bind pose), next to bake_hitboxes, to tell a box off its mesh from a drawing
-- error; again with no pattern to stop.
local show_verts
concommand.Add("bake_show_verts", function(_, _, args)
	show_verts = args[1] and string.lower(args[1]) or nil
end)
hook.Add("PostDrawTranslucentRenderables", "sck_bake_show_verts", function(depth, sky)
	if not show_verts or depth or sky then return end
	for _, pl in ipairs(player.GetBots()) do
		if pl:GetNWString("sckbake_side", "") == "" then continue end
		pl:SetupBones()
		local meshes, binds = util.GetModelMeshes(pl:GetModel(), 0, 0)
		if not meshes or not binds then continue end
		for _, m in ipairs(meshes) do
			for _, v in ipairs(m.verticies or m.vertices or {}) do
				local best
				for _, w in ipairs(v.weights or {}) do
					if not best or w.weight > best.weight then best = w end
				end
				local name = best and pl:GetBoneName(best.bone)
				local bind = best and (binds[best.bone] or binds[best.bone + 1])
				local bone_m = name and string.find(string.lower(name), show_verts, 1, true) and pl:GetBoneMatrix(best.bone)
				if bone_m and bind then
					local pos = (bone_m * bind.matrix) * v.pos
					render.DrawLine(pos - Vector(0.3, 0, 0), pos + Vector(0.3, 0, 0), Color(0, 255, 0), false)
					render.DrawLine(pos - Vector(0, 0, 0.3), pos + Vector(0, 0, 0.3), Color(0, 255, 0), false)
				end
			end
		end
	end
end)
-- bake_hit_test <bone name pattern>: shoots at every vertex of the side bots' model that the matching
-- bones carry, from where you stand, with the game's own hitbox traces, and prints how many hit the bot
-- and in which hitgroup: whether a model's hitboxes really cover that part of it.
concommand.Add("bake_hit_test", function(_, _, args)
	local pattern, me = string.lower(args[1] or ""), LocalPlayer()
	for _, pl in ipairs(player.GetBots()) do
		if pl:GetNWString("sckbake_side", "") == "" then continue end
		local meshes, binds = util.GetModelMeshes(pl:GetModel(), 0, pl:GetBodyGroups() and 0 or 0)
		if not meshes or not binds then continue end
		local shots, hits, groups, inside, worst = 0, 0, {}, 0, 0
		local boxes = {}
		for i = 0, (pl:GetHitBoxCount(0) or 0) - 1 do
			local b = pl:GetHitBoxBone(i, 0)
			boxes[b] = boxes[b] or {}
			local mins, maxs = pl:GetHitBoxBounds(i, 0)
			table.insert(boxes[b], {mins, maxs})
		end
		for _, m in ipairs(meshes) do
			for _, v in ipairs(m.verticies or m.vertices or {}) do
				local best
				for _, w in ipairs(v.weights or {}) do
					if not best or w.weight > best.weight then best = w end
				end
				local name = best and pl:GetBoneName(best.bone)
				local bind = best and (binds[best.bone] or binds[best.bone + 1])
				local bone_m = name and string.find(string.lower(name), pattern, 1, true) and pl:GetBoneMatrix(best.bone)
				if bone_m and bind then
					-- In its bone's frame: inside one of that bone's boxes, or how far out.
					local loc, out = bind.matrix * v.pos, math.huge
					for _, box in ipairs(boxes[best.bone] or {}) do
						local d = 0
						for _, k in ipairs({"x", "y", "z"}) do
							d = math.max(d, box[1][k] - loc[k], loc[k] - box[2][k])
						end
						out = math.min(out, d)
					end
					local pos = (bone_m * bind.matrix) * v.pos
					if out > 0.01 then
						-- Or inside any other box of the model (boxes on bones of their own, lined up with a part)
						local scale = pl:GetModelScale()
						for i = 0, (pl:GetHitBoxCount(0) or 0) - 1 do
							local hm = pl:GetBoneMatrix(pl:GetHitBoxBone(i, 0))
							local mins, maxs = pl:GetHitBoxBounds(i, 0)
							if hm and mins then
								local loc2 = WorldToLocal(pos, angle_zero, hm:GetTranslation(), hm:GetAngles()) / scale
								local d = 0
								for _, k in ipairs({"x", "y", "z"}) do
									d = math.max(d, mins[k] - loc2[k], loc2[k] - maxs[k])
								end
								out = math.min(out, d)
							end
						end
					end
					if out <= 0.01 then inside = inside + 1 elseif out < math.huge then worst = math.max(worst, out) end
					local dir = (pos - me:EyePos()):GetNormalized()
					local tr = util.TraceLine({start = pos - dir * 40, endpos = pos + dir * 1, mask = MASK_SHOT, filter = me})
					shots = shots + 1
					if tr.Entity == pl then
						hits = hits + 1
						groups[tr.HitGroup] = (groups[tr.HitGroup] or 0) + 1
					end
				end
			end
		end
		local text = {}
		for g, n in pairs(groups) do text[#text + 1] = g .. "=" .. n end
		MsgN(string.format("[SCKBAKE] HITTEST %s %s: %d of %d vertices hit (%.0f%%), hitgroups %s; %d inside a hitbox, worst %.2f out",
			pl:Nick(), pattern, hits, shots, shots > 0 and hits / shots * 100 or 0, table.concat(text, " "), inside, worst))
	end
end)
-- bake_side_partframes [bone]: where SCK really draws each world part of the side bots' weapons, in
-- the frame of a bone (default: each part's own root bone, through its rel chain): position and
-- angles, pose-independent, to check a part merged into a body model against what SCK does.
concommand.Add("bake_side_partframes", function(_, _, args)
	for _, pl in ipairs(player.GetBots()) do
		local wep = pl:GetNWString("sckbake_side", "") ~= "" and pl:GetActiveWeapon()
		if IsValid(wep) and wep.WElements then
			for name, el in SortedPairs(wep.WElements) do
				local root, seen = el, {}
				while root.rel and root.rel ~= "" and wep.WElements[root.rel] and not seen[root] do
					seen[root] = true
					root = wep.WElements[root.rel]
				end
				local bone = pl:LookupBone(args[1] or root.bone or "")
				local m = bone and pl:GetBoneMatrix(bone)
				local ent = el.modelEnt
				if m and IsValid(ent) then
					local p, a = WorldToLocal(ent:GetPos(), ent:GetAngles(), m:GetTranslation(), m:GetAngles())
					MsgN(string.format("[SCKBAKE] PART %s %s pos %.3f %.3f %.3f ang %.2f %.2f %.2f", pl:Nick(), name, p.x, p.y, p.z, a.p, a.y, a.r))
				end
			end
		end
	end
end)
-- bake_ragdolls: for 4 seconds, where each side bot's corpse is (the ragdoll the client made when it
-- died), so a corpse that falls through the floor, flies off or disappears shows in the console.
concommand.Add("bake_ragdolls", function()
	local untilT = CurTime() + 4
	timer.Create("sck_bake_ragdolls", 0.5, 0, function()
		for _, pl in ipairs(player.GetBots()) do
			if pl:GetNWString("sckbake_side", "") ~= "" then
				local rag = pl:GetRagdollEntity()
				if IsValid(rag) then
					local phys = rag:GetPhysicsObjectCount() > 0 and rag:GetPhysicsObjectNum(0)
					MsgN(string.format("[SCKBAKE] RAG %s %s at %s (died at %s) parts %d speed %.0f nodraw %s alpha %d", pl:Nick(),
						rag:GetModel(), tostring(rag:GetPos()), tostring(pl:GetPos()), rag:GetPhysicsObjectCount(),
						phys and phys:GetVelocity():Length() or -1, tostring(rag:GetNoDraw()), rag:GetColor().a))
				else
					MsgN("[SCKBAKE] RAG ", pl:Nick(), " none (alive ", tostring(pl:Alive()), ")")
				end
			end
		end
		if CurTime() > untilT then timer.Remove("sck_bake_ragdolls") end
	end)
end)
-- The bot in a new body model (bake_side_body) shows that body even for a class that hides its own
-- and draws an override model over it (an invisible body under a bonemerged
-- one). The override model is faded out (its alpha: hiding it would make the gamemode rebuild it), and the
-- class's PrePlayerDraw, which sets the body's blend to 0, is skipped for that bot.
hook.Add("PrePlayerDraw", "sck_bake_side_body", function(pl)
	if JOB.mode ~= "play" or pl:GetNWString("sckbake_side", "") ~= "body" then return end
	-- A class without an override model draws as usual (its own tint and all).
	local class = pl.GetZombieClassTable and pl:GetZombieClassTable()
	if not (class and class.OverrideModel) then return end
	local status = pl.status_overridemodel
	if IsValid(status) and IsValid(status.CSModel) then status.CSModel:SetColor(Color(255, 255, 255, 0)) end
	render.SetBlend(1)
	return false
end)
-- A body model swapped in alive (bake_side_body) keeps the bone list a class looked up on spawn for
-- the old one (cached m_*Arm bone lookups): cleared, so they're looked up again or not used.
hook.Add("Think", "sck_bake_side_body", function()
	for _, pl in ipairs(player.GetBots()) do
		if pl:GetNWString("sckbake_side", "") == "body" then
			for key in pairs(pl:GetTable()) do
				if isstring(key) and key:find("^m_.*Arm$") then pl[key] = nil end
			end
		end
	end
end)
-- bake_hitboxes: every bot's hitboxes drawn as wire boxes (left arm hits blue, head red, the rest
-- white), to check them against the model. Boxes are scaled with the model, as the game hits them.
local show_hitboxes = false
local HITGROUP_COLORS = {[HITGROUP_HEAD] = Color(255, 60, 60), [HITGROUP_LEFTARM] = Color(60, 140, 255)}
concommand.Add("bake_hitboxes", function(_, _, args)
	if args[1] then show_hitboxes = args[1] ~= "0" else show_hitboxes = not show_hitboxes end
	MsgN("[SCKBAKE] HITBOXES ", show_hitboxes and "on" or "off")
end)
-- Each bot's bones are set up again for this frame first: read later in the frame, an animated limb has
-- already moved on and the boxes look off it. (Not in PostPlayerDraw: another addon's hook returning a
-- value there stops the rest.)
hook.Add("PostDrawTranslucentRenderables", "sck_bake_hitboxes", function(depth, sky)
	if not show_hitboxes or depth or sky then return end
	for _, pl in ipairs(player.GetBots()) do
		if not pl:Alive() or not pl:GetHitboxSetCount() then continue end
		pl:SetupBones()
		for i = 0, (pl:GetHitBoxCount(0) or 0) - 1 do
			local bone = pl:GetHitBoxBone(i, 0)
			local m = bone and pl:GetBoneMatrix(bone)
			local mins, maxs = pl:GetHitBoxBounds(i, 0)
			if m and mins then
				local scale = pl:GetModelScale()
				render.DrawWireframeBox(m:GetTranslation(), m:GetAngles(), mins * scale, maxs * scale,
					HITGROUP_COLORS[pl:GetHitBoxHitGroup(i, 0)] or color_white, false)
			end
		end
	end
end)
-- bake_side_ref_parts: the left side bot's weapon draws the SCK world parts in
-- data/sck_bake/ref_welements.lua (a WElements table, e.g. from git before the parts were moved into
-- a model), on that bot only.
concommand.Add("bake_side_ref_parts", function()
	local text = file.Read("sck_bake/ref_welements.lua", "DATA")
	local make = text and CompileString("return " .. text, "sck_bake_ref", false)
	local ok, parts = isfunction(make), nil
	if ok then ok, parts = pcall(make) end
	if not ok or not istable(parts) then MsgN("[SCKBAKE] REF no parts: ", tostring(parts or make)) return end
	for _, pl in ipairs(player.GetBots()) do
		local wep = pl:GetNWString("sckbake_side", "") == "sck" and pl:GetActiveWeapon()
		if IsValid(wep) then
			wep.WElements = parts
			wep.wRenderOrder = nil
			wep:CreateSCKModels(parts)
			MsgN("[SCKBAKE] REF parts on ", pl:Nick())
		end
	end
end)
-- bake_unbake <class>: that class drawn with SCK from now on (its SCK changed since the bake).
concommand.Add("bake_unbake", function(_, _, args)
	if not args[1] then return end
	SCKBAKE_Looks[args[1]], SCKBAKE_Baked[args[1]] = nil, nil
	MsgN("[SCKBAKE] UNBAKED ", args[1])
end)
-- The side by side bots' labels.
local SIDE_LABELS = {sck = "SCK", baked = "Baked", body = "New body"}
hook.Add("PostDrawTranslucentRenderables", "sck_bake_side", function(depth, sky)
	if depth or sky then return end
	local view = EyeAngles()
	for _, pl in ipairs(player.GetBots()) do
		local label = SIDE_LABELS[pl:GetNWString("sckbake_side", "")]
		if label and pl:Alive() then
			local look = IsValid(pl:GetActiveWeapon()) and SCKBAKE_Looks[pl:GetActiveWeapon():GetClass()]
			local text = label == "Baked" and not look and "Baked (none: SCK)" or label
			cam.Start3D2D(pl:GetPos() + Vector(0, 0, pl:OBBMaxs().z + 10), Angle(0, view.yaw - 90, 90), 0.15)
				draw.SimpleTextOutlined(text, "DermaLarge", 0, 0, color_white, TEXT_ALIGN_CENTER, TEXT_ALIGN_BOTTOM, 2, color_black)
			cam.End3D2D()
		end
	end
end)
concommand.Add("bake_compare", function()
	play_baked = not play_baked
	apply_all()
	chat.AddText(Color(120, 200, 255), "[sck_bake] ", color_white, play_baked and "Baked models" or "SCK (as now)")
end)
concommand.Add("bake_list", function()
	local names = table.GetKeys(MANIFEST.classes or {})
	table.sort(names)
	for _, n in ipairs(names) do MsgN(n) end
	MsgN(#names, " baked classes")
end)

-- Recorded looks (typed entities, sck_bake.local.lua): their props hidden, the baked model drawn in
-- their place.
local hidden_props = setmetatable({}, {__mode = "k"})
hook.Add("PostDrawOpaqueRenderables", "sck_bake_play_props", function(depth, sky)
	if depth or sky then return end
	for _, ent in ipairs(ext("recorded_entities") or {}) do
		local key = recorded_class(ent)
		local w = key and SCKBAKE_Baked[key]
		local props = {}
		for name in pairs(w and w.parts.w or {}) do
			local p = prop_at(ent, name)
			if p then props[#props + 1] = p end
		end
		for _, p in ipairs(props) do
			p:SetNoDraw(true)
			hidden_props[p] = true
		end
		if w and #props > 0 then draw_baked(ent, "SCKBakeW", w, prop_elements(w), ent, false, nil, "w", RENDERGROUP_OPAQUE) end
	end
	-- Switched back to SCK: the props show again.
	if not play_baked then
		for p in pairs(hidden_props) do
			if IsValid(p) then p:SetNoDraw(false) end
			hidden_props[p] = nil
		end
	end
end)

----------------------------------------------------------------------------------------------------
-- Bug marks on any model, like the map bug logger's `bug` (garrysmod/lua/autorun/client/mall_bug_logger.lua)
-- but for models: a red laser shows the spot you aim at on a model (players, bots, NPCs, props, ragdolls,
-- shown models: by their hitboxes, or where the aim hits them if they have none), N (bind n modelbug) or `modelbug [note]`
-- marks it with a number stuck to that bone (it follows the model as it moves) and saves a screenshot
-- and the spot (model, bone, place on the bone, note) to data/sck_bake_marks/.
-- modelbugnote (a note box), modelbug_undo, modelbug_list, modelbug_clear, modelbug_laser (always on/off;
-- off, it shows only while the note box is open).
----------------------------------------------------------------------------------------------------
local MARKS_DIR = "sck_bake_marks"  -- not under sck_bake/: the play launcher empties that
local marks, mark_laser, mark_pending, mark_typing = {}, false, nil, false
local matLaser, matDot = Material("cable/redlaser"), Material("sprites/light_glow02_add")

-- Models near the line of aim (within reach and a narrow cone), so this stays cheap every frame.
local function mark_targets(eye, dir)
	local list, me = {}, LocalPlayer()
	local function consider(e)
		-- never your own first-person weapon or hands (they sit right at your eye)
		if not IsValid(e) or e == me or e:IsWeapon() or e:GetNoDraw() or e == me:GetViewModel() or e == me:GetHands() then return end
		local class = e:GetClass()
		if class == "viewmodel" or class == "gmod_hands" or class == "predicted_viewmodel" or e:GetOwner() == me then return end
		local model = e:GetModel()
		if not model or not string.EndsWith(model, ".mdl") or (e:IsPlayer() and not e:Alive()) then return end
		local to = e:WorldSpaceCenter() - eye
		local d = to:Length()
		if d > 2000 or d > 1 and to:GetNormalized():Dot(dir) < 0.8 then return end
		list[#list + 1] = e
	end
	for _, e in ipairs(ents.GetAll()) do consider(e) end
	for _, e in ipairs(SCKBAKE_Pair or {}) do consider(e) end
	return list
end

-- The nearest hitbox the aim passes through on any model; without hitboxes, where the aim hits it.
local function mark_aim()
	local pl = LocalPlayer()
	local eye, dir = pl:EyePos(), pl:EyeAngles():Forward()
	local best
	for _, ent in ipairs(mark_targets(eye, dir)) do
		ent:SetupBones()
		local scale = ent:GetModelScale()
		for i = 0, (ent:GetHitBoxCount(0) or 0) - 1 do
			local bone = ent:GetHitBoxBone(i, 0)
			local m = bone and ent:GetBoneMatrix(bone)
			local mins, maxs = ent:GetHitBoxBounds(i, 0)
			if m and mins then
				local hit = util.IntersectRayWithOBB(eye, dir * 4096, m:GetTranslation(), m:GetAngles(), mins * scale, maxs * scale)
				local d = hit and hit:Distance(eye)
				if d and (not best or d < best.dist) then best = {ent = ent, bone = bone, pos = hit, dist = d, matrix = m} end
			end
		end
	end
	local tr = util.TraceLine({start = eye, endpos = eye + dir * 4096, filter = pl})
	local hit_ent = IsValid(tr.Entity) and not tr.Entity:IsWorld() and tr.Entity:GetModel() and tr.Entity
	if hit_ent and (not best or tr.HitPos:Distance(eye) < best.dist - 0.5) and (hit_ent:GetHitBoxCount(0) or 0) == 0 then
		local bone = math.max(hit_ent:TranslatePhysBoneToBone(tr.PhysicsBone or 0) or 0, 0)
		hit_ent:SetupBones()
		local m = hit_ent:GetBoneMatrix(bone)
		if not m then
			m = Matrix()
			m:SetTranslation(hit_ent:GetPos())
			m:SetAngles(hit_ent:GetAngles())
		end
		return {ent = hit_ent, bone = bone, pos = tr.HitPos, dist = tr.HitPos:Distance(eye), matrix = m}
	end
	return best or {pos = tr.HitPos}
end

local function mark_save()
	file.CreateDir(MARKS_DIR)
	local lines = {}
	for _, m in ipairs(marks) do
		lines[#lines + 1] = util.TableToJSON({id = m.id, model = m.model, bone = m.bone_name, bone_pos = {m.lpos.x, m.lpos.y, m.lpos.z},
			pos = {m.wpos.x, m.wpos.y, m.wpos.z}, note = m.note, image = m.image, time = m.time,
			eye_pos = {m.eye_pos.x, m.eye_pos.y, m.eye_pos.z}, eye_ang = {m.eye_ang.p, m.eye_ang.y, m.eye_ang.r},
			eye_bone_pos = {m.eye_lpos.x, m.eye_lpos.y, m.eye_lpos.z}, eye_bone_ang = {m.eye_lang.p, m.eye_lang.y, m.eye_lang.r}, fov = m.fov})
	end
	file.Write(MARKS_DIR .. "/marks.txt", table.concat(lines, "\n") .. (#lines > 0 and "\n" or ""))
end

local function mark_add(note)
	local aim = mark_aim()
	if not aim.ent then chat.AddText(Color(240, 180, 90), "[Bug] Aim at a model to mark it.") return end
	local id = (marks[#marks] and marks[#marks].id or 0) + 1
	local lpos = WorldToLocal(aim.pos, Angle(), aim.matrix:GetTranslation(), aim.matrix:GetAngles())
	local m = {id = id, ent = aim.ent, bone = aim.bone, bone_name = aim.ent:GetBoneName(aim.bone) or "?", lpos = lpos, wpos = aim.pos,
		model = aim.ent:GetModel(), note = string.Trim(note or ""), image = string.format("mark_%03d.jpg", id), time = os.date("%Y-%m-%d %H:%M:%S"),
		eye_pos = LocalPlayer():EyePos(), eye_ang = LocalPlayer():EyeAngles(), fov = LocalPlayer():GetFOV()}
	-- your camera on the marked bone too, so the view can be had again in any pose or place (bake_cam_rel)
	m.eye_lpos, m.eye_lang = WorldToLocal(m.eye_pos, m.eye_ang, aim.matrix:GetTranslation(), aim.matrix:GetAngles())
	marks[#marks + 1] = m
	mark_pending = {frames = 3, mark = m}
	mark_save()
	surface.PlaySound("buttons/button14.wav")
	chat.AddText(Color(90, 220, 140), "[Bug #" .. id .. "] ", color_white, m.note ~= "" and m.note or "(marked)",
		Color(170, 180, 195), "  " .. m.bone_name)
end

concommand.Add("modelbug", function(_, _, _, argStr) mark_add(argStr) end)
concommand.Add("modelbug_undo", function()
	local m = table.remove(marks)
	if m then mark_save() chat.AddText(Color(240, 180, 90), "[Bug] Took back #" .. m.id) end
end)
concommand.Add("modelbug_list", function()
	for _, m in ipairs(marks) do MsgN(string.format("#%d %s  %s  %s", m.id, m.bone_name, m.model, m.note)) end
end)
concommand.Add("modelbug_clear", function()
	marks = {}
	mark_save()
	chat.AddText(Color(240, 180, 90), "[Bug] Cleared all marks.")
end)
concommand.Add("modelbug_laser", function(_, _, args)
	if args[1] then mark_laser = args[1] ~= "0" else mark_laser = not mark_laser end
end)

-- bake_cam_bone <who> <bone> <around> <pitch> <distance>: the view orbits a bone of a model, following it as
-- it moves (who: a bot's name, or "pair" for the first shown model; around: degrees from behind it, by its
-- facing; pitch: degrees, + looks down). No HUD or hands while on. bake_cam_bone alone: back to normal.
-- bake_cam <x y z pitch yaw>: the view from a set place (a mark's saved camera); bake_cam alone: off.
local cam_bone, cam_fixed
concommand.Add("bake_cam_bone", function(_, _, a)
	cam_bone = a[2] and {who = a[1], bone = a[2], yaw = tonumber(a[3]) or 0, pitch = tonumber(a[4]) or 0, dist = tonumber(a[5]) or 30} or nil
end)
concommand.Add("bake_cam", function(_, _, a)
	cam_fixed = a[5] and {origin = Vector(tonumber(a[1]), tonumber(a[2]), tonumber(a[3])), angles = Angle(tonumber(a[4]), tonumber(a[5]), 0)} or nil
end)
-- bake_cam_rel <who> <bone> <x y z> <pitch yaw roll>: the view placed on a bone (a mark's eye_bone_pos and
-- eye_bone_ang), following it; bake_cam_rel alone: off.
local cam_rel
concommand.Add("bake_cam_rel", function(_, _, a)
	cam_rel = a[8] and {who = a[1], bone = a[2], pos = Vector(tonumber(a[3]), tonumber(a[4]), tonumber(a[5])),
		ang = Angle(tonumber(a[6]), tonumber(a[7]), tonumber(a[8])), fov = tonumber(a[9])} or nil
end)
local function cam_target(who)
	if who == "pair" then return SCKBAKE_Pair and SCKBAKE_Pair[1] end
	for _, b in ipairs(player.GetBots()) do
		if b:Nick() == who then return b end
	end
end
hook.Add("CalcView", "sck_bake_cam", function(pl, origin, angles, fov)
	if cam_fixed then return {origin = cam_fixed.origin, angles = cam_fixed.angles, fov = fov, drawviewer = false} end
	if cam_rel then
		local e = cam_target(cam_rel.who)
		local b = IsValid(e) and e:LookupBone(cam_rel.bone)
		if b then
			e:SetupBones()
			local m = e:GetBoneMatrix(b)
			if m then
				local p, a = LocalToWorld(cam_rel.pos, cam_rel.ang, m:GetTranslation(), m:GetAngles())
				return {origin = p, angles = a, fov = cam_rel.fov or fov, drawviewer = false, znear = 1}
			end
		end
	end
	if not cam_bone then return end
	local e = cam_target(cam_bone.who)
	local b = IsValid(e) and e:LookupBone(cam_bone.bone)
	if not b then return end
	e:SetupBones()
	local m = e:GetBoneMatrix(b)
	if not m then return end
	local ang = Angle(cam_bone.pitch, e:GetAngles().y + cam_bone.yaw, 0)
	return {origin = m:GetTranslation() - ang:Forward() * cam_bone.dist, angles = ang, fov = 60, drawviewer = false, znear = 1}
end)
hook.Add("PreDrawViewModel", "sck_bake_cam", function() if cam_bone or cam_fixed or cam_rel then return true end end)
hook.Add("HUDShouldDraw", "sck_bake_cam", function() if cam_bone or cam_fixed or cam_rel then return false end end)
-- modelbugnote: a note box; the laser shows where the mark goes while it's open.
concommand.Add("modelbugnote", function()
	local frame = vgui.Create("DFrame")
	frame:SetTitle("Mark a model bug (Enter to save, Esc to cancel)")
	frame:SetSize(460, 86)
	frame:Center()
	frame:MakePopup()
	mark_typing = true
	frame.OnClose = function() mark_typing = false end
	local entry = vgui.Create("DTextEntry", frame)
	entry:Dock(FILL)
	entry:DockMargin(8, 8, 8, 8)
	entry:SetPlaceholderText("e.g. hole under the shoulder / skin poking through / stretched")
	entry:RequestFocus()
	entry.OnEnter = function(self)
		local text = self:GetValue()
		frame:Close()
		timer.Simple(0.08, function() mark_add(text) end)
	end
end)

-- The screenshot a few frames later, without the laser in it.
hook.Add("PostRender", "sck_bake_marks_shot", function()
	if not mark_pending then return end
	if mark_pending.frames > 0 then mark_pending.frames = mark_pending.frames - 1 return end
	local m = mark_pending.mark
	mark_pending = nil
	local bytes = render.Capture({format = "jpeg", quality = 90, x = 0, y = 0, w = ScrW(), h = ScrH()})
	if bytes then file.Write(MARKS_DIR .. "/" .. m.image, bytes) end
end)

hook.Add("PostDrawTranslucentRenderables", "sck_bake_marks", function(depth, sky)
	if depth or sky then return end
	local view = EyeAngles()
	for _, m in ipairs(marks) do
		if IsValid(m.ent) then
			local bm = m.ent:GetBoneMatrix(m.bone)
			if bm then m.wpos = LocalToWorld(m.lpos, Angle(), bm:GetTranslation(), bm:GetAngles()) end
		end
		render.SetMaterial(matDot)
		render.DrawSprite(m.wpos, 2.5, 2.5, Color(255, 220, 40))
		cam.IgnoreZ(true)
		cam.Start3D2D(m.wpos + Vector(0, 0, 2), Angle(0, view.y - 90, 90), 0.06)
			draw.SimpleTextOutlined("#" .. m.id, "DermaLarge", 0, 0, Color(255, 220, 40), TEXT_ALIGN_CENTER, TEXT_ALIGN_BOTTOM, 2, color_black)
		cam.End3D2D()
		cam.IgnoreZ(false)
	end
	if (mark_laser or mark_typing) and not mark_pending then
		local pl = LocalPlayer()
		local aim = mark_aim()
		local from = pl:EyePos() + EyeAngles():Right() * 6 - EyeAngles():Up() * 5
		render.SetMaterial(matLaser)
		render.DrawBeam(from, aim.pos, 0.6, 0, 1, Color(255, 40, 40))
		render.SetMaterial(matDot)
		render.DrawSprite(aim.pos, aim.ent and 3 or 1.5, aim.ent and 3 or 1.5, Color(255, 60, 60))
	end
end)
