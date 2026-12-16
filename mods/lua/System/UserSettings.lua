-----------------------------------------------------
--
-- UserSettings
-- [FF7FS local preservation] Reads user settings.ini (pushed by PC/VR launcher
-- and/or synced over HTTP from the local server for Quest 3 Wi-Fi) and applies:
--   * Custom UMG FPS counter overlay with configurable font size, corner & ms
--   * Runtime UE4 ConsoleVariables (render_scale, max_fps, graphics_preset, msaa)
--   * Startup master audio volume
--   * Laya Lobby button & corner logo visibility flags
--   * Battle Royale event lottery chance & periodic [Perf] logging toggle
--
-----------------------------------------------------
Global.UserSettings = Global.UserSettings or {}
local M = Global.UserSettings

local SETTINGS_PATHS = {
	"/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/ff7fs_settings.ini",
	"/data/data/com.square_enix.android_googleplay.ff7fsww/files/ff7fs_settings.ini",
}

local DEFAULTS = {
	display = {
		resolution = "2400x1080",
		render_scale = 60,
		max_fps = 25,
		graphics_preset = "low",
		start_maximized = false,
		fullscreen = false,
	},
	hud = {
		show_fps = false,
		fps_font_size = 28,
		fps_position = "top_right",
		fps_show_ms = false,
	},
	audio = {
		volume_master = 100,
	},
	laya = {
		show_button = true,
		show_corner_logo = true,
		mode = "auto",
	},
	gameplay = {
		language = "auto",
		force_event = "off", -- DEVELOPMENT ONLY (see settings.ini)
		force_event_timing = "official", -- DEVELOPMENT ONLY: official | landing
		buster_sword = "off", -- [FF7FS local preservation] Buster Sword (Mimic): on | zack | cloud | off (see settings.ini)
		perf_log = false,
		show_collision = false, -- [FF7FS local preservation] Costa del Sol collision wireframe overlay (on / off)
	},
	controls = {
		mouse_sensitivity = 1.0,
		invert_y = false,
	},
	emulator = {
		avd_ram_mb = 8192,
		avd_cores = 0,
	},
	vr = {
		msaa = 2,
	},
}

M._values = M._values or {}
M._explicit = M._explicit or {}
M._hasLoaded = M._hasLoaded or false
M._installed = M._installed or false
M._runtimeApplied = false
M._volumeApplied = false
M._serverSynced = false
M._serverSyncAttempts = 0
M._nextServerSyncAt = 1.5
M._listeners = M._listeners or {}

M._fpsHud = M._fpsHud or {
	root = nil,
	bg = nil,
	lbl = nil,
	layoutSig = "",
	clock = 0.0,
	frames = 0,
	elapsed = 0.0,
	nextCreateTry = 0.0,
	loggedInit = false,
}

local function trim( s )
	if s == nil then return "" end
	return ( string.gsub( tostring( s ), "^%s*(.-)%s*$", "%1" ) )
end

local function parseTyped( raw, defaultVal )
	local v = trim( raw )
	if type( defaultVal ) == "boolean" then
		local lv = string.lower( v )
		if lv == "true" or lv == "1" or lv == "yes" or lv == "on" then return true end
		if lv == "false" or lv == "0" or lv == "no" or lv == "off" then return false end
		return defaultVal
	elseif type( defaultVal ) == "number" then
		local n = tonumber( v )
		if n ~= nil then return n end
		return defaultVal
	end
	return v
end

local function resetToDefaults()
	M._values = {}
	M._explicit = {}
	for sec, tbl in pairs( DEFAULTS ) do
		M._values[ sec ] = {}
		M._explicit[ sec ] = {}
		for k, v in pairs( tbl ) do
			M._values[ sec ][ k ] = v
		end
	end
end

function M.parseString( text )
	resetToDefaults()
	if type( text ) ~= "string" or text == "" then
		return false
	end
	local curSec = ""
	local parsedAny = false
	for line in string.gmatch( text, "[^\r\n]+" ) do
		local clean = trim( line )
		if clean ~= "" and string.sub( clean, 1, 1 ) ~= "#" and string.sub( clean, 1, 1 ) ~= ";" then
			local sec = string.match( clean, "^%[([^%]]+)%]$" )
			if sec ~= nil then
				curSec = string.lower( trim( sec ) )
			else
				local k, v = string.match( clean, "^([^=]+)=(.*)$" )
				if k ~= nil and curSec ~= "" then
					-- Strip inline comments starting with # or ;
					v = string.gsub( v, "%s+[#;].*$", "" )
					local lk = string.lower( trim( k ) )
					local defTbl = DEFAULTS[ curSec ]
					if M._values[ curSec ] == nil then M._values[ curSec ] = {} end
					if M._explicit[ curSec ] == nil then M._explicit[ curSec ] = {} end
					local defVal = defTbl and defTbl[ lk ]
					M._values[ curSec ][ lk ] = parseTyped( v, defVal )
					M._explicit[ curSec ][ lk ] = true
					parsedAny = true
				end
			end
		end
	end
	if parsedAny then
		M._hasLoaded = true
	end
	return parsedAny
end

function M.loadFromDisk()
	resetToDefaults()
	for _, path in ipairs( SETTINGS_PATHS ) do
		local f = io.open( path, "r" )
		if f ~= nil then
			local content = f:read( "a" ) or ""
			f:close()
			if M.parseString( content ) then
				if ff7fsLog then
					pcall( ff7fsLog, string.format(
						"[UserSettings] Loaded %s (show_fps=%s font=%s pos=%s laya_btn=%s laya_logo=%s dev_force_event=%s)",
						path,
						tostring( M.get( "hud", "show_fps", false ) ),
						tostring( M.get( "hud", "fps_font_size", 28 ) ),
						tostring( M.get( "hud", "fps_position", "top_right" ) ),
						tostring( M.get( "laya", "show_button", true ) ),
						tostring( M.get( "laya", "show_corner_logo", true ) ),
						tostring( M.get( "gameplay", "force_event", "off" ) )
					) )
				end
				return true
			end
		end
	end
	return false
end

function M.saveToDisk( rawText )
	if type( rawText ) ~= "string" or rawText == "" then return false end
	for _, path in ipairs( SETTINGS_PATHS ) do
		local f = io.open( path, "w" )
		if f ~= nil then
			f:write( rawText )
			f:close()
			return true
		end
	end
	return false
end

function M.get( section, key, fallback )
	local sec = M._values[ string.lower( tostring( section or "" ) ) ]
	if sec ~= nil then
		local val = sec[ string.lower( tostring( key or "" ) ) ]
		if val ~= nil then return val end
	end
	return fallback
end

function M.isExplicit( section, key )
	local sec = M._explicit[ string.lower( tostring( section or "" ) ) ]
	return ( sec ~= nil and sec[ string.lower( tostring( key or "" ) ) ] == true )
end

function M.registerChangeListener( fn )
	if type( fn ) ~= "function" then return end
	M._listeners[ #M._listeners + 1 ] = fn
end

local function notifyListeners()
	for i = #M._listeners, 1, -1 do
		local ok = pcall( M._listeners[ i ] )
		if not ok then
			table.remove( M._listeners, i )
		end
	end
end

local function execCvar( cmd )
	if CommonUtility == nil or CommonUtility.executeConsoleCommand == nil then return end
	pcall( CommonUtility.executeConsoleCommand, cmd )
end

function M.applyRuntimeSettings()
	if not M._hasLoaded then return false end
	if UEDataStore == nil or UEDataStore.getWorldContext == nil or UEDataStore.getWorldContext() == nil then
		return false
	end

	-- Graphics preset CVars (only when explicitly configured in settings.ini)
	if M.isExplicit( "display", "graphics_preset" ) then
		local preset = string.lower( tostring( M.get( "display", "graphics_preset", "low" ) ) )
		if preset == "low" then
			execCvar( "r.ShadowQuality 0" )
			execCvar( "r.PostProcessAAQuality 0" )
			execCvar( "r.BloomQuality 0" )
			execCvar( "r.MotionBlurQuality 0" )
			execCvar( "r.MaterialQualityLevel 0" )
			execCvar( "r.DetailMode 0" )
			execCvar( "r.MaxAnisotropy 2" )
			execCvar( "r.ParticleLODBias 2" )
			execCvar( "r.Streaming.PoolSize 384" )
			execCvar( "r.Streaming.MipBias 1" )
		elseif preset == "medium" then
			execCvar( "r.ShadowQuality 1" )
			execCvar( "r.PostProcessAAQuality 2" )
			execCvar( "r.BloomQuality 2" )
			execCvar( "r.MotionBlurQuality 0" )
			execCvar( "r.MaterialQualityLevel 1" )
			execCvar( "r.DetailMode 1" )
			execCvar( "r.MaxAnisotropy 4" )
			execCvar( "r.ParticleLODBias 1" )
			execCvar( "r.Streaming.PoolSize 768" )
			execCvar( "r.Streaming.MipBias 0" )
		elseif preset == "high" then
			execCvar( "r.ShadowQuality 3" )
			execCvar( "r.PostProcessAAQuality 4" )
			execCvar( "r.BloomQuality 4" )
			execCvar( "r.MotionBlurQuality 0" )
			execCvar( "r.MaterialQualityLevel 2" )
			execCvar( "r.DetailMode 2" )
			execCvar( "r.MaxAnisotropy 8" )
			execCvar( "r.ParticleLODBias 0" )
			execCvar( "r.Streaming.PoolSize 1536" )
			execCvar( "r.Streaming.MipBias 0" )
		elseif preset == "vr" then
			execCvar( "r.PostProcessAAQuality 0" )
			execCvar( "r.MotionBlurQuality 0" )
			if M.isExplicit( "vr", "msaa" ) then
				local msaa = math.max( 0, math.min( 4, math.floor( tonumber( M.get( "vr", "msaa", 2 ) ) or 2 ) ) )
				execCvar( "r.MobileMSAA " .. tostring( msaa ) )
			end
		end
	end

	if M.isExplicit( "display", "render_scale" ) then
		local rs = math.max( 40, math.min( 150, math.floor( tonumber( M.get( "display", "render_scale", 60 ) ) or 60 ) ) )
		execCvar( "r.ScreenPercentage " .. tostring( rs ) )
	end

	if M.isExplicit( "display", "max_fps" ) then
		local mf = math.max( 0, math.min( 240, math.floor( tonumber( M.get( "display", "max_fps", 25 ) ) or 25 ) ) )
		execCvar( "t.MaxFPS " .. tostring( mf ) )
	end

	M._runtimeApplied = true

	-- Apply startup master audio volume once
	if not M._volumeApplied and M.isExplicit( "audio", "volume_master" ) then
		local volPct = math.max( 0, math.min( 100, tonumber( M.get( "audio", "volume_master", 100 ) ) or 100 ) )
		local volNorm = volPct / 100.0
		pcall( function()
			if StSoundLibrary ~= nil and StSoundLibrary.SetVolume ~= nil and EStSoundType ~= nil then
				StSoundLibrary.SetVolume( UEDataStore.getWorldContext(), EStSoundType.Master, volNorm )
				M._volumeApplied = true
			end
		end )
	end
	return true
end

-----------------------------------------------------
-- Custom UMG FPS Counter Overlay (configurable font size & corner)
-----------------------------------------------------
local function getCornerLayout( posName )
	local p = string.lower( trim( posName or "top_right" ) )
	if p == "top_left" then
		return 0.0, 0.0, 0.0, 0.0, 18.0, 16.0
	elseif p == "bottom_left" then
		return 0.0, 1.0, 0.0, 1.0, 18.0, -16.0
	elseif p == "bottom_right" then
		return 1.0, 1.0, 1.0, 1.0, -18.0, -16.0
	end
	return 1.0, 0.0, 1.0, 0.0, -18.0, 16.0
end

local function destroyFpsHud()
	local h = M._fpsHud
	if h.root ~= nil then
		pcall( function()
			if slua ~= nil and slua.isValid( h.root ) then
				h.root:RemoveFromViewport()
			end
		end )
	end
	h.root = nil
	h.bg = nil
	h.lbl = nil
	h.layoutSig = ""
end

local function ensureFpsHud()
	local h = M._fpsHud
	local fontSize = math.max( 14, math.min( 48, math.floor( tonumber( M.get( "hud", "fps_font_size", 28 ) ) or 28 ) ) )
	local posName = string.lower( trim( M.get( "hud", "fps_position", "top_right" ) ) )
	local showMs = ( M.get( "hud", "fps_show_ms", false ) == true )
	local sig = tostring( fontSize ) .. "|" .. posName .. "|" .. tostring( showMs )

	if h.root ~= nil and slua ~= nil and slua.isValid( h.root ) then
		local inVp = false
		pcall( function() inVp = h.root:IsInViewport() end )
		if inVp and h.lbl ~= nil and slua.isValid( h.lbl ) and h.layoutSig == sig then
			pcall( h.root.SetVisibility, h.root, ESlateVisibility.HitTestInvisible )
			return true
		end
		if h.layoutSig ~= sig then
			destroyFpsHud()
		end
	end

	if h.clock < ( h.nextCreateTry or 0.0 ) then
		return false
	end
	h.nextCreateTry = h.clock + 0.5

	local okBuild, errBuild = pcall( function()
		if LuaUtility == nil or PathUtility == nil or UEDataStore == nil or UEDataStore.getWorldContext() == nil then
			return
		end
		local root = LuaUtility.loadUI( PathUtility.getUIUMGPath( "Lobby/Common/Backgorund2d_WBP.Backgorund2d_WBP" ) )
		if root == nil then return end
		local bgOrig = root:FindWidget( "background" )
		if bgOrig == nil then return end
		local canvas = bgOrig:GetParent()
		if canvas == nil then return end

		bgOrig:SetVisibility( ESlateVisibility.Collapsed )
		root:SetVisibility( ESlateVisibility.HitTestInvisible )
		canvas:SetVisibility( ESlateVisibility.HitTestInvisible )

		local ancX, ancY, alignX, alignY, offX, offY = getCornerLayout( posName )
		local boxW = showMs and math.floor( fontSize * 9.2 + 28 ) or math.floor( fontSize * 4.5 + 26 )
		local boxH = math.floor( fontSize * 1.65 + 10 )
		local scale = fontSize / 24.0
		if scale < 0.55 then scale = 0.55 elseif scale > 2.4 then scale = 2.4 end

		-- Translucent pill backdrop
		local whiteTex = slua.loadObject( "/Engine/EngineResources/WhiteSquareTexture.WhiteSquareTexture" )
		local bgImg = ExImage()
		if whiteTex ~= nil then
			bgImg:SetBrushFromTexture( whiteTex, false )
		end
		bgImg:SetColorAndOpacity( FLinearColor( 0.03, 0.05, 0.09, 0.74 ) )
		bgImg:SetVisibility( ESlateVisibility.HitTestInvisible )
		local bgSlot = canvas:AddChildToCanvas( bgImg )
		if bgSlot ~= nil then
			local anchors = FAnchors()
			anchors.Minimum = FVector2D( ancX, ancY )
			anchors.Maximum = FVector2D( ancX, ancY )
			bgSlot:SetAnchors( anchors )
			bgSlot:SetAlignment( FVector2D( alignX, alignY ) )
			bgSlot:SetAutoSize( false )
			bgSlot:SetSize( FVector2D( boxW, boxH ) )
			bgSlot:SetPosition( FVector2D( offX, offY ) )
		end

		-- Large scalable FPS text centered inside the backdrop
		local fontAsset = nil
		pcall( function()
			fontAsset = FontHolder.getInstance():getFontData( Define.FontName.DEFAULT_LARGE_WHITE )
				or FontHolder.getInstance():getFontData( Define.FontName.DEFAULT_MEDIUM_WHITE )
		end )
		local lbl = ExTextBlock()
		if fontAsset ~= nil then
			pcall( lbl.SetFontDataAsset, lbl, fontAsset )
		end
		lbl:SetText( showMs and "-- FPS (-- ms)" or "-- FPS" )
		pcall( lbl.SetColorAndOpacity, lbl, FSlateColor( FLinearColor( 0.30, 0.96, 0.48, 1.0 ) ) )
		lbl:SetVisibility( ESlateVisibility.HitTestInvisible )
		lbl:SetRenderTransformPivot( FVector2D( 0.5, 0.5 ) )
		pcall( lbl.SetRenderScale, lbl, FVector2D( scale, scale ) )
		local lblSlot = canvas:AddChildToCanvas( lbl )
		if lblSlot ~= nil then
			local anchors = FAnchors()
			anchors.Minimum = FVector2D( ancX, ancY )
			anchors.Maximum = FVector2D( ancX, ancY )
			lblSlot:SetAnchors( anchors )
			lblSlot:SetAlignment( FVector2D( 0.5, 0.5 ) )
			lblSlot:SetAutoSize( true )
			local cx = offX + ( 0.5 - alignX ) * boxW
			local cy = offY + ( 0.5 - alignY ) * boxH
			lblSlot:SetPosition( FVector2D( cx, cy ) )
		end

		root:AddToViewport( 8600 )
		h.root = root
		h.bg = bgImg
		h.lbl = lbl
		h.layoutSig = sig

		if not h.loggedInit then
			h.loggedInit = true
			if ff7fsLog then
				pcall( ff7fsLog, string.format( "[UserSettings] FPS HUD active (font=%d scale=%.2f pos=%s ms=%s)", fontSize, scale, posName, tostring( showMs ) ) )
			end
		end
	end )
	if not okBuild and ff7fsLog then
		pcall( ff7fsLog, "[UserSettings] FPS HUD build err: " .. tostring( errBuild ) )
	end
	return ( h.root ~= nil and slua ~= nil and slua.isValid( h.root ) )
end

local function tryServerSync()
	if M._serverSynced or M._serverSyncAttempts >= 3 then return end
	if ConnectionManager == nil or ConnectionManager.getInstance == nil then return end
	local cm = ConnectionManager.getInstance()
	if cm == nil or cm.fetchUserSettings == nil then return end
	local url = cm._lobbyUrl or ( cm.getEntryUrl and cm:getEntryUrl() ) or ""
	if url == "" then return end

	M._serverSyncAttempts = M._serverSyncAttempts + 1
	M._nextServerSyncAt = M._fpsHud.clock + 3.0
	cm:fetchUserSettings( function( ok, data )
		if not ok or type( data ) ~= "table" or type( data.raw ) ~= "string" or data.raw == "" then
			return
		end
		M._serverSynced = true
		M.saveToDisk( data.raw )
		M.parseString( data.raw )
		M._runtimeApplied = false
		M._volumeApplied = false
		M.applyRuntimeSettings()
		if ff7fsLog then
			pcall( ff7fsLog, "[UserSettings] Synced settings.ini from local server." )
		end
		notifyListeners()
	end )
end

local function tickUserSettings( dt )
	local h = M._fpsHud
	local step = tonumber( dt ) or 0.016
	if step < 0.0001 then step = 0.0001 elseif step > 0.5 then step = 0.5 end
	h.clock = h.clock + step

	if not M._runtimeApplied and M._hasLoaded then
		M.applyRuntimeSettings()
	end
	if not M._serverSynced and h.clock >= ( M._nextServerSyncAt or 1.5 ) then
		tryServerSync()
	end

	if M.get( "hud", "show_fps", false ) ~= true then
		if h.root ~= nil and slua ~= nil and slua.isValid( h.root ) then
			pcall( h.root.SetVisibility, h.root, ESlateVisibility.Collapsed )
		end
		return
	end

	h.frames = h.frames + 1
	h.elapsed = h.elapsed + step

	if not ensureFpsHud() then return end

	if h.elapsed >= 0.25 then
		local fps = h.frames / h.elapsed
		local ms = ( h.elapsed / h.frames ) * 1000.0
		h.frames = 0
		h.elapsed = 0.0

		local showMs = ( M.get( "hud", "fps_show_ms", false ) == true )
		local text = showMs
			and string.format( "%.0f FPS (%.1f ms)", fps, ms )
			or string.format( "%.0f FPS", fps )
		local col
		if fps >= 45.0 then
			col = FLinearColor( 0.30, 0.96, 0.48, 1.0 )
		elseif fps >= 22.0 then
			col = FLinearColor( 1.00, 0.85, 0.25, 1.0 )
		else
			col = FLinearColor( 1.00, 0.32, 0.30, 1.0 )
		end
		pcall( function()
			if h.lbl ~= nil and slua ~= nil and slua.isValid( h.lbl ) then
				h.lbl:SetText( text )
				h.lbl:SetColorAndOpacity( FSlateColor( col ) )
			end
		end )
	end
end

function M.install()
	if not M._hasLoaded then
		M.loadFromDisk()
	end
	if M._installed then return end
	M._installed = true
	pcall( function()
		if TickFrameManager ~= nil and TickFrameManager.getInstance ~= nil then
			TickFrameManager.getInstance():registerGlobalTickFunc( Define.TickFramePriority.SCENE, tickUserSettings )
		end
	end )
end

-- Parse immediately on require() so LobbyView / BattleSystem / ScalabilityUtility can query settings right away
M.loadFromDisk()

return M
