-----------------------------------------------------
--
-- LayaDirector
-- [FF7FS local preservation] Isolated Strategic Laya Battle Royale AI module:
--   1. PC AI Companion (Ally on same team OR Rival on opposite team; never hijacks solo PC)
--   2. Strategic Multi-Bot Enemy Director (PC + Quest 3 VR):
--      - Honest perception ONLY (LineOfSightTo + close-range sound + 15s last-seen memory; NO wallhack!)
--      - Hazard Zone survival planning (reads SafeZone.TargetZone & shrink timer -> rotate_zone via NavMesh)
--      - Real Battle Royale objectives (TreasureRoom / Locker / MoogleBank / CrashBoxes -> loot & gear up)
--      - Distinct tactical styles: snipe, ambush (crouch & surprise), take_cover (break LOS, reload & heal),
--        flank, hunt (last-seen pursuit), attack, retreat (fight back + heal)
--      - NavMesh MoveToLocation + smart anti-stuck escape so bots never loop inside creeks/walls!
-- When toggled OFF from the Lobby "Laya" switch, zero Laya logic runs and the game behaves 100% vanilla.
--
-----------------------------------------------------
Global.LayaDirector = Global.LayaDirector or {}
local M = Global.LayaDirector

local STATE_FILE = "/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/laya_enabled.txt"
local AUTO_BATTLE_FILE = "/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/laya_auto_battle.txt"
local COMPANION_OVERRIDE_FILE = "/data/user/0/com.square_enix.android_googleplay.ff7fsww/files/ai_companion_enabled.txt"
local BOT_STYLES = { "hunter", "ambusher", "sniper", "looter" }

M._enabled = nil
M._playerBotEnabled = false

local function round1( v )
	if v == nil then return 0 end
	return math.floor( v * 10.0 + 0.5 ) / 10.0
end

local function emitTeleEvent( bs, evName, detail, extra )
	pcall( function()
		if not ConnectionManager or not ConnectionManager.getInstance then return end
		local cm = ConnectionManager.getInstance()
		if cm == nil or cm.sendTelemetry == nil then return end
		local body = extra or {}
		body.kind = "event"
		body.event = tostring( evName or "EVT" )
		body.detail = tostring( detail or "" )
		body.match_id = tostring( math.floor( ( bs and bs._ff7fsMatchStartTime ) or 0 ) )
		body.t = round1( ( bs and bs._ff7fsBotClock ) or 0 )
		body.bot_on = ( M._playerBotEnabled == true )
		cm:sendTelemetry( body )
	end )
end

local function readHpPct( ch )
	local raw = 100.0
	pcall( function()
		if ch.GetDisplayHealthRate ~= nil then
			raw = ch:GetDisplayHealthRate() or 100.0
		elseif ch.GetHealthRate ~= nil then
			raw = ( ch:GetHealthRate() or 1.0 ) * 100.0
		end
	end )
	if raw > 0.0 and raw <= 1.05 then raw = raw * 100.0 end
	return math.max( 0.0, math.min( 100.0, raw ) )
end

local function dist2D( a, b )
	if a == nil or b == nil then return 999.0 end
	local ax, ay = a.X or a.x, a.Y or a.y
	local bx, by = b.X or b.x, b.Y or b.y
	if ax == nil or ay == nil or bx == nil or by == nil then return 999.0 end
	local dx, dy = ax - bx, ay - by
	return math.sqrt( dx * dx + dy * dy ) / 100.0
end

local function dist3D( a, b )
	local dx, dy = a.X - b.X, a.Y - b.Y
	local dz = ( a.Z or 0.0 ) - ( b.Z or 0.0 )
	return math.sqrt( dx * dx + dy * dy + dz * dz ) / 100.0
end

-----------------------------------------------------
-- Session ON/OFF toggle (ALWAYS starts OFF on every fresh game launch)
-----------------------------------------------------
M._enabled = false

function M.isEnabled()
	return M._enabled == true
end

function M.setEnabled( enabled )
	local flag = ( enabled == true )
	M._enabled = flag
	pcall( ff7fsLog, "[LayaDirector] Mode switched to " .. ( flag and "ON" or "OFF (Vanilla)" ) )
	pcall( function()
		if ConnectionManager and ConnectionManager.getInstance and ConnectionManager.getInstance().sendDiagLog then
			ConnectionManager.getInstance():sendDiagLog( "LAYA_MODE", flag and "ON" or "OFF" )
		end
	end )
	return M._enabled
end

function M.toggle()
	return M.setEnabled( not M.isEnabled() )
end

-----------------------------------------------------
-- In-battle Player Autopilot ("BOT ON/OFF" in Battle HUD next to Settings & inside Battle Options, only when Laya = ON)
-----------------------------------------------------
M._botToggleViews = M._botToggleViews or {}

function M.registerBotToggleView( view )
	if view == nil then return end
	M._botToggleViews[ view ] = true
end

function M.unregisterBotToggleView( view )
	if view == nil then return end
	M._botToggleViews[ view ] = nil
end

function M.syncBotToggleViews()
	local isOn = M.isPlayerBotEnabled()
	for v, _ in pairs( M._botToggleViews ) do
		if type( v ) == "table" and v.ff7fsUpdateBotToggleVisual ~= nil then
			pcall( v.ff7fsUpdateBotToggleVisual, v, isOn )
		end
	end
end

function M.isAutoBattleFlag()
	local on = false
	pcall( function()
		local f = io.open( AUTO_BATTLE_FILE, "r" )
		if f ~= nil then
			local txt = ( f:read( "*a" ) or "" ):gsub( "%s+", "" )
			f:close()
			on = ( txt == "1" )
		end
	end )
	return on
end

function M.isPlayerBotEnabled()
	return M.isEnabled() and ( M._playerBotEnabled == true )
end

function M.setPlayerBotEnabled( enabled )
	local flag = ( enabled == true ) and M.isEnabled()
	M._playerBotEnabled = flag
	M.syncBotToggleViews()
	pcall( ff7fsLog, "[LayaPlayerBot] Autopilot switched to " .. ( flag and "ON" or "OFF" ) )
	pcall( function()
		if ConnectionManager and ConnectionManager.getInstance and ConnectionManager.getInstance().sendDiagLog then
			ConnectionManager.getInstance():sendDiagLog( "LAYA_PLAYER_BOT", flag and "ON" or "OFF" )
		end
	end )
	return M._playerBotEnabled
end

function M.togglePlayerBot()
	return M.setPlayerBotEnabled( not M._playerBotEnabled )
end

-----------------------------------------------------
-- Cleanup helpers
-----------------------------------------------------
function M.cleanupAiCompanion( bs )
	if bs == nil then return end
	if bs._ff7fsAiFireHeld then
		bs._ff7fsAiFireHeld = false
		pcall( function()
			if Define and Define.InputActionType and Define.InputActionType.ATTACK then
				InputActionManager.getInstance():sendActionEventToBattlePlayer( Define.InputActionType.ATTACK, EInputEvent.IE_Released )
			end
		end )
	end
	if bs._ff7fsAiMeleeHeld then
		bs._ff7fsAiMeleeHeld = false
		pcall( function()
			if Define and Define.InputActionType and Define.InputActionType.MELEE_ATTACK then
				InputActionManager.getInstance():sendActionEventToBattlePlayer( Define.InputActionType.MELEE_ATTACK, EInputEvent.IE_Released )
			end
		end )
	end
	if bs._ff7fsAiAimHeld then
		bs._ff7fsAiAimHeld = false
		pcall( function()
			local ps = UEDataStore.getPlayerState()
			local ch = ( ps ~= nil ) and ps:GetCurrentCharacter() or nil
			if isValid( ch ) and ch.ChangeAim ~= nil then ch:ChangeAim( false ) end
		end )
	end
	if bs._ff7fsAiSprintHeld then
		bs._ff7fsAiSprintHeld = false
		pcall( function()
			local ps = UEDataStore.getPlayerState()
			local ch = ( ps ~= nil ) and ps:GetCurrentCharacter() or nil
			if isValid( ch ) and ch.RpcS_SetSprint ~= nil then ch:RpcS_SetSprint( false ) end
		end )
	end
	if bs._ff7fsAiCrouched then
		bs._ff7fsAiCrouched = false
		pcall( function()
			local ps = UEDataStore.getPlayerState()
			local ch = ( ps ~= nil ) and ps:GetCurrentCharacter() or nil
			if isValid( ch ) and ch.CrouchEvent ~= nil then ch:CrouchEvent() end
		end )
	end
	if bs._ff7fsAiJumpHeld then
		bs._ff7fsAiJumpHeld = false
		pcall( function()
			if Define and Define.InputActionType and Define.InputActionType.JUMP then
				InputActionManager.getInstance():sendActionEventToBattlePlayer( Define.InputActionType.JUMP, EInputEvent.IE_Released )
			end
		end )
	end
	bs._ff7fsAiClimbStart = nil
	if bs._ff7fsAiAxisHeld then
		bs._ff7fsAiAxisHeld = false
		pcall( function()
			local iam = InputActionManager and InputActionManager.getInstance and InputActionManager.getInstance() or nil
			if iam ~= nil then
				iam:setAxisValue( "W", 0 )
				iam:setAxisValue( "A", 0 )
			end
		end )
	end
end

local function releaseBotStateInputs( st, pawn )
	if st == nil then return end
	if isValid( pawn ) then
		if st.gunHeld then
			pcall( function() if pawn.GunAttack ~= nil then pawn:GunAttack( 0, false ) end end )
		end
		if st.meleeHeld then
			pcall( function() if pawn.MeleeAttackEvent ~= nil then pawn:MeleeAttackEvent( false ) end end )
		end
		if st.aimHeld then
			pcall( function() if pawn.ChangeAim ~= nil then pawn:ChangeAim( false ) end end )
		end
		if st.sprintHeld then
			pcall( function() if pawn.RpcS_SetSprint ~= nil then pawn:RpcS_SetSprint( false ) end end )
		end
		if st.crouched then
			pcall( function() if pawn.CrouchEvent ~= nil then pawn:CrouchEvent() end end )
		end
	end
	st.gunHeld = false
	st.meleeHeld = false
	st.aimHeld = false
	st.sprintHeld = false
	st.crouched = false
end

function M.disposeBattle( bs )
	-- Always reset player BOT autopilot to OFF when leaving a match so the next match starts manual
	M._playerBotEnabled = false
	if bs == nil then return end
	M.cleanupAiCompanion( bs )
	if type( bs._ff7fsLayaBots ) == "table" then
		for _, st in pairs( bs._ff7fsLayaBots ) do
			releaseBotStateInputs( st, st.pawn )
			st.pawn = nil
			st.ctrl = nil
		end
		bs._ff7fsLayaBots = nil
	end
end

-----------------------------------------------------
-- World intelligence readers (Safe Zone + Chests/Treasures/Lockers)
-----------------------------------------------------
local function readZoneInfo( gameState )
	local info = {
		valid = false,
		tgtCenter = nil,
		tgtRadiusM = 9999.0,
		curCenter = nil,
		curRadiusM = 9999.0,
		waitSec = 999.0,
		shrinkSec = 0.0,
		shrinking = false,
	}
	pcall( function()
		local hz = gameState.HazardZone
		if not isValid( hz ) then return end
		local sz = hz.SafeZone
		if sz == nil then return end
		local cur = sz.CurrentZone
		local tgt = sz.TargetZone
		if cur ~= nil and cur.CenterLocation ~= nil and ( cur.Radius or 0 ) > 100.0 then
			info.curCenter = cur.CenterLocation
			info.curRadiusM = cur.Radius / 100.0
			info.valid = true
		end
		if tgt ~= nil and tgt.CenterLocation ~= nil and ( tgt.Radius or 0 ) > 100.0 then
			info.tgtCenter = tgt.CenterLocation
			info.tgtRadiusM = tgt.Radius / 100.0
			info.valid = true
		elseif info.curCenter ~= nil then
			info.tgtCenter = info.curCenter
			info.tgtRadiusM = info.curRadiusM
		end
		if hz.GetNextMoveStartWaitSeconds ~= nil then
			info.waitSec = tonumber( hz:GetNextMoveStartWaitSeconds() ) or 999.0
		end
		if hz.GetMoveStopRemainSeconds ~= nil then
			info.shrinkSec = tonumber( hz:GetMoveStopRemainSeconds() ) or 0.0
			info.shrinking = ( info.shrinkSec > 0.5 )
		end
	end )
	return info
end

-- Crash-safe slua wrapper for K2_ProjectPointToNavigation: handles ALL slua out-param conventions
-- (returned as 2nd value, mutated in-place into outVec, OR boolean-only hit confirmation where probe is walkable!)
local function projectNavPoint( world, navCls, navData, probe, extent )
	if not isValid( world ) or navCls == nil or navCls.K2_ProjectPointToNavigation == nil or not isValid( navData ) then
		return false, nil
	end
	local outVec = FVector( 0.0, 0.0, 0.0 )
	local ok, hit, retVec = pcall( navCls.K2_ProjectPointToNavigation, world, probe, outVec, navData, nil, extent )
	if ok and hit == true then
		if retVec ~= nil and retVec.Z ~= nil and ( retVec.X ~= 0.0 or retVec.Y ~= 0.0 or retVec.Z ~= 0.0 ) then
			return true, retVec
		end
		if outVec ~= nil and outVec.Z ~= nil and ( outVec.X ~= 0.0 or outVec.Y ~= 0.0 or outVec.Z ~= 0.0 ) then
			return true, outVec
		end
		-- slua returned boolean-only hit=true (matching BattleSystem player_on_nav=true): probe is confirmed walkable!
		return true, probe
	end
	return false, nil
end

-- =========================================================================
-- [FF7FS local preservation] Laya 3D LIDAR Wall-Height Scanner, Live Local
-- 2.5D Occupancy/Height Map (2m cells), and Bounded A* Obstacle Route Planner
-- Uses ONLY proven crash-safe CommonUtility.useLineTraceSingle + native
-- StBattleLibrary TArray factories (zero Lua-table TArray risk!).
-- =========================================================================
local LIDAR_GRID_CM = 200.0 -- 2.0m x 2.0m local map cells
local LIDAR_RAY_ANGLES = { 0, 22, -22, 45, -45, 75, -75, 110, -110, 145, -145, 180 }

local function lidarCellCoord( x, y )
	return math.floor( x / LIDAR_GRID_CM ), math.floor( y / LIDAR_GRID_CM )
end

local function lidarCellKey( gx, gy )
	return tostring( gx ) .. "," .. tostring( gy )
end

local function getLidarTraceParams( bs, player )
	local objTypes = bs._ff7fsLidarObjTypes
	if objTypes == nil then
		pcall( function()
			if StBattleLibrary ~= nil and StBattleLibrary.GetEmptyTraceSignalObjectTypes ~= nil and ECollisionChannel ~= nil then
				local ot = StBattleLibrary.GetEmptyTraceSignalObjectTypes()
				if ot ~= nil and ot.Add ~= nil then
					ot:Add( StBattleLibrary.ConvertToObjectType( ECollisionChannel.ECC_WorldStatic ) )
					if ECollisionChannel.ECC_WorldDynamic ~= nil then
						ot:Add( StBattleLibrary.ConvertToObjectType( ECollisionChannel.ECC_WorldDynamic ) )
					end
					if ECollisionChannel.ECC_Destructible ~= nil then
						ot:Add( StBattleLibrary.ConvertToObjectType( ECollisionChannel.ECC_Destructible ) )
					end
					objTypes = ot
				end
			end
		end )
		bs._ff7fsLidarObjTypes = objTypes
	end
	local ign = nil
	pcall( function()
		if StBattleLibrary ~= nil and StBattleLibrary.GetEmptyTraceSignalIgnoreActors ~= nil then
			ign = StBattleLibrary.GetEmptyTraceSignalIgnoreActors()
			if ign ~= nil and ign.Add ~= nil and isValid( player ) then
				ign:Add( player )
			end
		end
	end )
	return objTypes, ign
end

local function traceLidarRay( startLoc, endLoc, objTypes, ign )
	if objTypes == nil or ign == nil or CommonUtility == nil or CommonUtility.useLineTraceSingle == nil then
		return false, nil, nil, 999.0, nil
	end
	local ok, isHit, hitRes = pcall( CommonUtility.useLineTraceSingle, startLoc, endLoc, objTypes, ign, false )
	if ok and isHit == true and hitRes ~= nil then
		local ip = hitRes.ImpactPoint
		local nrm = hitRes.ImpactNormal
		local act = hitRes.Actor
		if ip ~= nil and ip.X ~= nil and ip.Y ~= nil then
			local dM = dist3D( startLoc, ip )
			return true, ip, nrm, dM, act
		end
	end
	return false, nil, nil, 999.0, nil
end

local function isDoorActor( act )
	if act == nil then return false end
	local ok, s = pcall( tostring, act )
	if ok and type( s ) == "string" then
		local ls = string.lower( s )
		if string.find( ls, "door", 1, true ) ~= nil or string.find( ls, "gate", 1, true ) ~= nil then
			return true
		end
	end
	return false
end

local function isStairActor( act )
	if act == nil then return false end
	local ok, s = pcall( tostring, act )
	if ok and type( s ) == "string" then
		local ls = string.lower( s )
		if string.find( ls, "stair", 1, true ) ~= nil or string.find( ls, "ramp", 1, true ) ~= nil
			or string.find( ls, "ladder", 1, true ) ~= nil or string.find( ls, "escalat", 1, true ) ~= nil
			or string.find( ls, "step", 1, true ) ~= nil then
			return true
		end
	end
	return false
end

local function scanLidarMap( bs, player, myLoc, curYawDeg, clock )
	bs._ff7fsAiLocalMap = bs._ff7fsAiLocalMap or {}
	bs._ff7fsAiLidarScan = bs._ff7fsAiLidarScan or {
		fwDistM = -1, fwHeight = 0, fwState = "clear", fwNx = 0, fwNy = 0,
		shoulderNudge = 0, kneeBlocked = false, windowAhead = false, doorAhead = false,
		openAngles = {}, nFree = 0, nClimb = 0, nTall = 0,
	}
	if clock < ( bs._ff7fsAiLidarNext or 0 ) then
		return bs._ff7fsAiLidarScan
	end
	bs._ff7fsAiLidarNext = clock + 0.22

	local objTypes, ign = getLidarTraceParams( bs, player )
	if objTypes == nil or ign == nil then
		return bs._ff7fsAiLidarScan
	end

	local lmap = bs._ff7fsAiLocalMap
	local myGx, myGy = lidarCellCoord( myLoc.X, myLoc.Y )
	lmap[ lidarCellKey( myGx, myGy ) ] = { state = "free", height = 0, z = myLoc.Z, t = clock }

	-- Inject live doors from BattlePlayerDataStore._doorList directly into the local map as passable "door" cells!
	pcall( function()
		local pDS = ( bs ~= nil ) and bs._battlePlayerDataStore or nil
		if pDS ~= nil and type( pDS._doorList ) == "table" then
			for _, door in pairs( pDS._doorList ) do
				if door ~= nil and door.rawData ~= nil and isValid( door.rawData ) then
					local dLoc = nil
					pcall( function() dLoc = door.rawData:K2_GetActorLocation() end )
					if dLoc ~= nil then
						local dgx, dgy = lidarCellCoord( dLoc.X, dLoc.Y )
						lmap[ lidarCellKey( dgx, dgy ) ] = { state = "door", height = 0, z = dLoc.Z or myLoc.Z, t = clock }
					end
				end
			end
		end
	end )

	-- True height calibration relative to UE4 character capsule center (myLoc.Z ~= floor + 88cm):
	--   +15cm (~103cm above floor) = waist / window sill / railing / door body
	--   +68cm (~156cm above floor) = window opening / head-chest pass-through
	--   +165cm (~253cm above floor) = climbable low wall / doorway & window header
	--   +225cm (~313cm above floor) = max FF7FS parkour height (~3.1m)
	local rayStart = FVector( myLoc.X, myLoc.Y, myLoc.Z + 15.0 )
	local maxRangeCm = 1400.0 -- 14m visible external LIDAR horizon
	local scan = {
		fwDistM = -1, fwHeight = 0, fwState = "clear", fwNx = 0, fwNy = 0, fwIp = nil,
		shoulderNudge = 0, kneeBlocked = false, windowAhead = false, doorAhead = false,
		facadeWidthM = 0, facadeOpenings = nil,
		openAngles = {}, nFree = 0, nClimb = 0, nTall = 0,
	}

	for _, relDeg in ipairs( LIDAR_RAY_ANGLES ) do
		local angRad = math.rad( ( curYawDeg or 0.0 ) + relDeg )
		local ux, uy = math.cos( angRad ), math.sin( angRad )
		local rayEnd = FVector( rayStart.X + ux * maxRangeCm, rayStart.Y + uy * maxRangeCm, rayStart.Z )
		local hit, ip, nrm, dM, hitAct = traceLidarRay( rayStart, rayEnd, objTypes, ign )
		local clearDistCm = hit and math.max( 0.0, ( dM * 100.0 ) - 90.0 ) or maxRangeCm

		-- Mark clear cells along the visible ray as walkable "free" (preserve known doors/windows)
		local step = 180.0
		while step <= clearDistCm do
			local cx, cy = lidarCellCoord( myLoc.X + ux * step, myLoc.Y + uy * step )
			local ck = lidarCellKey( cx, cy )
			local prev = lmap[ ck ]
			if prev == nil or ( prev.state ~= "dead_end" and prev.state ~= "door" and prev.state ~= "window" ) or ( clock - ( prev.t or 0 ) ) > 20.0 then
				lmap[ ck ] = { state = "free", height = 0, z = myLoc.Z, t = clock }
			end
			step = step + 180.0
		end

		if hit and ip ~= nil then
			local wState = "tall_wall"
			local wHeight = 600
			if isDoorActor( hitAct ) then
				-- Recognized Door: passable! Never mark as an impassable wall!
				wState = "door"
				wHeight = 0
				if math.abs( relDeg ) <= 22 and dM <= 4.5 then scan.doorAhead = true end
			elseif isStairActor( hitAct ) or ( nrm ~= nil and ( nrm.Z or 0 ) >= 0.34 and ( nrm.Z or 0 ) <= 0.88 ) then
				-- Recognized Stairs / Ramp / Ladder: walkable upward path!
				wState = "stairs"
				wHeight = 0
				bs._ff7fsAiKnownStairs = bs._ff7fsAiKnownStairs or {}
				bs._ff7fsAiKnownStairs[ lidarCellKey( lidarCellCoord( ip.X, ip.Y ) ) ] = { X = ip.X, Y = ip.Y, Z = ip.Z or myLoc.Z, t = clock }
			elseif ( math.abs( relDeg ) <= 75 and dM <= 6.2 ) or dM <= 3.8 then
				-- Probe 3 true floor-calibrated heights:
				--   +68cm  (~156cm above ground: open window / low-prop / stair slope)
				--   +165cm (~253cm above ground: climbable low wall OR window header)
				--   +225cm (~313cm above ground: max real FF7FS parkour height ~3.1m)
				local probeLenCm = math.min( maxRangeCm, ( dM * 100.0 ) + 220.0 )
				local winS = FVector( myLoc.X, myLoc.Y, myLoc.Z + 68.0 )
				local winE = FVector( myLoc.X + ux * probeLenCm, myLoc.Y + uy * probeLenCm, myLoc.Z + 68.0 )
				local hitWin, _, _, winDM = traceLidarRay( winS, winE, objTypes, ign )
				local midClear = ( not hitWin ) or ( winDM > ( dM + 1.05 ) )
				-- Geometric staircase signature: +68cm ray hits 0.40m..1.85m DEEPER than +15cm ray (rising steps!)
				local isStairSlope = hitWin and ( winDM >= ( dM + 0.40 ) ) and ( winDM <= ( dM + 1.85 ) )

				local lowS = FVector( myLoc.X, myLoc.Y, myLoc.Z + 165.0 )
				local lowE = FVector( myLoc.X + ux * probeLenCm, myLoc.Y + uy * probeLenCm, myLoc.Z + 165.0 )
				local hitLow, _, _, lowDM = traceLidarRay( lowS, lowE, objTypes, ign )
				local topClear = ( not hitLow ) or ( lowDM > ( dM + 1.0 ) )

				if isStairSlope then
					-- Rising staircase steps detected geometrically! Walkable & logged for high-ground/upper-floor climbing!
					wState = "stairs"
					wHeight = 0
					bs._ff7fsAiKnownStairs = bs._ff7fsAiKnownStairs or {}
					bs._ff7fsAiKnownStairs[ lidarCellKey( lidarCellCoord( ip.X, ip.Y ) ) ] = { X = ip.X, Y = ip.Y, Z = ip.Z or myLoc.Z, t = clock }
				elseif midClear and not topClear then
					-- Solid sill at ~103cm, OPEN at ~156cm, solid header at ~253cm -> WINDOW!
					wState = "window"
					wHeight = 115
					if math.abs( relDeg ) <= 22 and dM <= 3.2 then scan.windowAhead = true end
				elseif midClear and topClear then
					-- Low prop / railing / crate (<= 135cm) -> quick single-jump vault!
					wState = "low_prop"
					wHeight = 100
				elseif topClear then
					-- Climbable low wall (1.5m..2.5m) -> reliable parkour wall-climb!
					wState = "low_wall"
					wHeight = 240
				else
					local hiS = FVector( myLoc.X, myLoc.Y, myLoc.Z + 225.0 )
					local hiE = FVector( myLoc.X + ux * probeLenCm, myLoc.Y + uy * probeLenCm, myLoc.Z + 225.0 )
					local hitHi = traceLidarRay( hiS, hiE, objTypes, ign )
					if not hitHi then
						wState = "climb_wall"
						wHeight = 305
					else
						wState = "tall_wall"
						wHeight = 650
					end
				end
			end

			local hgx, hgy = lidarCellCoord( ip.X, ip.Y )
			local hk = lidarCellKey( hgx, hgy )
			if hgx ~= myGx or hgy ~= myGy then
				local prevCell = lmap[ hk ]
				-- Never overwrite a known passable door or window with a tall_wall from a frame graze
				if not ( prevCell ~= nil and ( prevCell.state == "door" or prevCell.state == "window" ) and ( clock - ( prevCell.t or 0 ) ) < 15.0 and wState == "tall_wall" ) then
					lmap[ hk ] = {
						state = wState, height = wHeight, z = ip.Z or myLoc.Z, t = clock,
						nx = ( nrm ~= nil and nrm.X ) or -ux, ny = ( nrm ~= nil and nrm.Y ) or -uy,
					}
				end
			end

			-- Track closest obstacle directly in front cone (0 and +-22 deg)
			if math.abs( relDeg ) <= 22 then
				if scan.fwDistM < 0 or dM < scan.fwDistM then
					scan.fwDistM = dM
					scan.fwHeight = wHeight
					scan.fwState = wState
					scan.fwNx = ( nrm ~= nil and nrm.X ) or -ux
					scan.fwNy = ( nrm ~= nil and nrm.Y ) or -uy
					scan.fwIp = FVector( ip.X, ip.Y, ip.Z or myLoc.Z )
				end
			end
			scan.openAngles[ #scan.openAngles + 1 ] = { ux = ux, uy = uy, clearM = dM, state = wState, h = wHeight }
		else
			scan.openAngles[ #scan.openAngles + 1 ] = { ux = ux, uy = uy, clearM = 14.0, state = "clear", h = 0 }
		end
	end

	-- END-TO-END WALL FACADE SCANNER:
	-- When LIDAR detects an UN-CLIMBABLE wall/structure ahead (<=8.5m), sweep laterally along the wall tangent
	-- from end to end (+-11m in 1.05m fine steps) to measure exact wall width, corners, EVERY doorway/entrance,
	-- and EVERY vaultable window — populating the 2.5D map & giving Laya exact coordinates to pass through!
	if scan.fwState == "tall_wall" and scan.fwDistM > 0 and scan.fwDistM <= 8.5 and scan.fwIp ~= nil
		and clock >= ( bs._ff7fsAiFacadeNext or 0 ) then
		bs._ff7fsAiFacadeNext = clock + 0.45
		local nx, ny = scan.fwNx or 0.0, scan.fwNy or 0.0
		local nMag = math.sqrt( nx * nx + ny * ny )
		if nMag > 0.15 then
			nx, ny = nx / nMag, ny / nMag
			-- Ensure normal points toward Laya (outward from wall face)
			if ( nx * ( myLoc.X - scan.fwIp.X ) + ny * ( myLoc.Y - scan.fwIp.Y ) ) < 0.0 then
				nx, ny = -nx, -ny
			end
			local tx, ty = -ny, nx -- unit tangent vector parallel to the wall facade
			local p0x, p0y = scan.fwIp.X, scan.fwIp.Y
			local zWaist = myLoc.Z + 15.0  -- ~103cm above ground (door body / window sill)
			local zWin   = myLoc.Z + 68.0  -- ~156cm above ground (open window cavity)
			local zHead  = myLoc.Z + 165.0 -- ~253cm above ground (door/window lintel vs open air past corner)

			local openings = {}
			local minWallS, maxWallS = 0.0, 0.0
			local nDoors, nWins, nCorners = 0, 0, 0

			for _, sideDir in ipairs( { -1.0, 1.0 } ) do
				local openRun = 0
				for stepIdx = 1, 11 do
					local s = sideDir * stepIdx * 105.0 -- 1.05m lateral resolution along wall
					local wx = p0x + tx * s
					local wy = p0y + ty * s
					-- Probe from 1.25m in front of the wall face to 2.15m behind it (3.4m punch-through)
					local sFrontX, sFrontY = wx + nx * 125.0, wy + ny * 125.0
					local sBackX, sBackY   = wx - nx * 215.0, wy - ny * 215.0
					local hitW, ipW, _, dW, actW = traceLidarRay(
						FVector( sFrontX, sFrontY, zWaist ), FVector( sBackX, sBackY, zWaist ), objTypes, ign )
					local isDoorHit = hitW and isDoorActor( actW )
					local waistClear = ( not hitW ) or ( dW > 2.35 ) or isDoorHit

					local cgx, cgy = lidarCellCoord( wx, wy )
					local cKey = lidarCellKey( cgx, cgy )

					if waistClear then
						-- Check header (+253cm above floor) to distinguish a DOORWAY (lintel above!) from a STRUCTURE CORNER (open sky!)
						local hitH, _, _, dH = traceLidarRay(
							FVector( sFrontX, sFrontY, zHead ), FVector( sBackX, sBackY, zHead ), objTypes, ign )
						local hasHeader = hitH and ( dH <= 2.35 )
						if isDoorHit or hasHeader then
							-- EXACT ENTRANCE / DOORWAY FOUND!
							openRun = 0
							nDoors = nDoors + 1
							lmap[ cKey ] = { state = "door", height = 0, z = myLoc.Z, t = clock, nx = nx, ny = ny }
							openings[ #openings + 1 ] = {
								kind = "door", s = s,
								x = wx, y = wy,
								-- Pass-through waypoint 1.3m inside the doorway so she walks cleanly through!
								passX = wx - nx * 130.0, passY = wy - ny * 130.0,
							}
						else
							-- Open air past the wall end -> STRUCTURE CORNER!
							openRun = openRun + 1
							lmap[ cKey ] = { state = "free", height = 0, z = myLoc.Z, t = clock }
							if openRun == 1 then
								nCorners = nCorners + 1
								-- Step slightly wide (1.3m past edge) and around the corner
								local cx = wx + tx * ( sideDir * 70.0 )
								local cy = wy + ty * ( sideDir * 70.0 )
								openings[ #openings + 1 ] = {
									kind = "corner", s = s,
									x = cx, y = cy,
									passX = cx - nx * 150.0, passY = cy - ny * 150.0,
								}
							elseif openRun >= 2 then
								break -- reached open ground past this end of the structure!
							end
						end
					else
						openRun = 0
						if s < minWallS then minWallS = s end
						if s > maxWallS then maxWallS = s end
						-- Waist hit solid wall/sill: probe WINDOW height (~156cm above floor) to find exact vaultable windows!
						local hitWin, _, _, dWin = traceLidarRay(
							FVector( sFrontX, sFrontY, zWin ), FVector( sBackX, sBackY, zWin ), objTypes, ign )
						local winClear = ( not hitWin ) or ( dWin > ( dW + 0.95 ) )
						if winClear then
							-- EXACT VAULTABLE WINDOW FOUND!
							nWins = nWins + 1
							lmap[ cKey ] = { state = "window", height = 115, z = myLoc.Z, t = clock, nx = nx, ny = ny }
							openings[ #openings + 1 ] = {
								kind = "window", s = s,
								x = wx, y = wy,
								passX = wx - nx * 140.0, passY = wy - ny * 140.0,
							}
						else
							-- Solid un-climbable wall segment: fill 2.5D map from end to end!
							if cgx ~= myGx or cgy ~= myGy then
								local prevC = lmap[ cKey ]
								if not ( prevC ~= nil and ( prevC.state == "door" or prevC.state == "window" ) and ( clock - ( prevC.t or 0 ) ) < 15.0 ) then
									lmap[ cKey ] = { state = "tall_wall", height = 650, z = ( ipW and ipW.Z ) or myLoc.Z, t = clock, nx = nx, ny = ny }
								end
							end
						end
					end
				end
			end

			local widthM = ( maxWallS - minWallS ) / 100.0
			scan.facadeWidthM = widthM
			if #openings > 0 then
				scan.facadeOpenings = openings
				bs._ff7fsAiFacadeOpenings = openings
				bs._ff7fsAiFacadeWallIp = FVector( p0x, p0y, myLoc.Z )
				bs._ff7fsAiFacadeWallN = { x = nx, y = ny }
				bs._ff7fsAiFacadeUntil = clock + 3.2
				if clock >= ( bs._ff7fsAiFacadeLogNext or 0 ) then
					bs._ff7fsAiFacadeLogNext = clock + 6.0
					pcall( ff7fsLog, string.format( "[LayaFacade] wall=%.1fm doors=%d windows=%d corners=%d",
						widthM, nDoors, nWins, nCorners ) )
				end
			end
		end
	end

	-- Small-prop shoulder feelers (+-12 deg @ 2.5m) + knee-height curb/debris feeler (0 deg, Z+34cm @ 1.85m)
	-- Prevents snagging on lamp posts, barrels, doorjambs, low curbs & boxes WITHOUT stopping or ANTI_STUCK!
	local rad0 = math.rad( curYawDeg or 0.0 )
	local radL = math.rad( ( curYawDeg or 0.0 ) - 13.0 )
	local radR = math.rad( ( curYawDeg or 0.0 ) + 13.0 )
	local hitL, _, _, dL, actL = traceLidarRay( rayStart, FVector( rayStart.X + math.cos( radL ) * 250.0, rayStart.Y + math.sin( radL ) * 250.0, rayStart.Z ), objTypes, ign )
	local hitR, _, _, dR, actR = traceLidarRay( rayStart, FVector( rayStart.X + math.cos( radR ) * 250.0, rayStart.Y + math.sin( radR ) * 250.0, rayStart.Z ), objTypes, ign )
	local leftBlocked = hitL and ( not isDoorActor( actL ) ) and dL < 2.2
	local rightBlocked = hitR and ( not isDoorActor( actR ) ) and dR < 2.2
	if leftBlocked and not rightBlocked then
		scan.shoulderNudge = 1.0 -- glide smoothly right around left-side prop/doorjamb
	elseif rightBlocked and not leftBlocked then
		scan.shoulderNudge = -1.0 -- glide smoothly left around right-side prop/doorjamb
	end

	-- Ankle/shin step feeler (TRUE ~34cm above feet = myLoc.Z - 54cm, since UE4 ActorLocation.Z is capsule center ~88cm above ground!)
	-- Detects little steps, curbs, low railings & debris at 0 deg and +-18 deg so Laya cleanly hops right over them!
	local shinZ = myLoc.Z - 54.0
	local waistZ = myLoc.Z + 12.0
	for _, sOff in ipairs( { 0.0, -18.0, 18.0 } ) do
		local sRad = math.rad( ( curYawDeg or 0.0 ) + sOff )
		local sux, suy = math.cos( sRad ), math.sin( sRad )
		local shinS = FVector( myLoc.X, myLoc.Y, shinZ )
		local shinE = FVector( myLoc.X + sux * 165.0, myLoc.Y + suy * 165.0, shinZ )
		local hitShin, _, _, dShin, actShin = traceLidarRay( shinS, shinE, objTypes, ign )
		if hitShin and ( not isDoorActor( actShin ) ) and ( not isStairActor( actShin ) ) and dShin < 1.55 then
			local wS = FVector( myLoc.X, myLoc.Y, waistZ )
			local wE = FVector( myLoc.X + sux * 195.0, myLoc.Y + suy * 195.0, waistZ )
			local hitW = traceLidarRay( wS, wE, objTypes, ign )
			if not hitW then
				scan.kneeBlocked = true -- little step/curb/railing at her feet -> clean single-jump hop!
				break
			end
		end
	end

	-- Periodic pruning + summary stats for telemetry (every 5s)
	if clock >= ( bs._ff7fsAiLidarPruneNext or 0 ) then
		bs._ff7fsAiLidarPruneNext = clock + 5.0
		local nF, nC, nT = 0, 0, 0
		for k, cell in pairs( lmap ) do
			if ( clock - ( cell.t or 0 ) ) > 55.0 then
				lmap[ k ] = nil
			else
				if cell.state == "free" or cell.state == "door" then nF = nF + 1
				elseif cell.state == "low_prop" or cell.state == "window" or cell.state == "low_wall" or cell.state == "climb_wall" then nC = nC + 1
				else nT = nT + 1 end
			end
		end
		bs._ff7fsAiLidarCounts = { free = nF, climb = nC, tall = nT }
	end
	local cnt = bs._ff7fsAiLidarCounts or { free = 0, climb = 0, tall = 0 }
	scan.nFree, scan.nClimb, scan.nTall = cnt.free, cnt.climb, cnt.tall
	bs._ff7fsAiLidarScan = scan

	if not bs._ff7fsAiLidarLogged then
		bs._ff7fsAiLidarLogged = true
		pcall( ff7fsLog, string.format( "[LayaLidar] READY! fw=%.1fm(%s h=%dcm) rays=%d",
			scan.fwDistM, tostring( scan.fwState ), scan.fwHeight, #scan.openAngles ) )
	end
	return scan
end

-- Bounded A* Local Route Planner on Laya's 2m Occupancy/Height Grid (max 160 expansions, <0.5ms!)
-- Returns BOTH immediate direction AND full committed waypoint list so Laya glides smoothly without flip-flopping!
local ASTAR_DIRS = {
	{ 1, 0, 1.0 }, { -1, 0, 1.0 }, { 0, 1, 1.0 }, { 0, -1, 1.0 },
	{ 1, 1, 1.414 }, { 1, -1, 1.414 }, { -1, 1, 1.414 }, { -1, -1, 1.414 },
}

local function planLocalAStarRoute( bs, myLoc, destLoc, scan )
	local rawDx, rawDy = destLoc.X - myLoc.X, destLoc.Y - myLoc.Y
	local rawMag = math.sqrt( rawDx * rawDx + rawDy * rawDy )
	if rawMag < 10.0 then return 1.0, 0.0, 0, "clear", 0, nil end
	local goalUx, goalUy = rawDx / rawMag, rawDy / rawMag

	local lmap = bs._ff7fsAiLocalMap
	if lmap == nil then return goalUx, goalUy, 0, "clear", 0, nil end

	local sx, sy = lidarCellCoord( myLoc.X, myLoc.Y )
	local horizonCm = math.min( rawMag, 3400.0 )
	local gx, gy = lidarCellCoord( myLoc.X + goalUx * horizonCm, myLoc.Y + goalUy * horizonCm )
	if gx == sx and gy == sy then return goalUx, goalUy, 1, "clear", 0, nil end

	local wantClimbStairs = ( ( destLoc.Z or myLoc.Z ) - myLoc.Z ) > 110.0
	local function cellMoveCost( cx, cy )
		local c = lmap[ lidarCellKey( cx, cy ) ]
		if c == nil then return 1.28, "unknown", 0 end
		if c.state == "free" then return 1.0, "free", 0 end
		if c.state == "stairs" then return wantClimbStairs and 0.65 or 0.90, "stairs", 0 end
		if c.state == "door" then return 1.05, "door", 0 end
		if c.state == "low_prop" then return 1.35, "low_prop", c.height or 100 end
		if c.state == "window" then return 1.48, "window", c.height or 115 end
		if c.state == "low_wall" then return 2.6, "low_wall", c.height or 240 end
		if c.state == "climb_wall" then return 4.6, "climb_wall", c.height or 305 end
		return nil, c.state, c.height or 650 -- tall_wall / dead_end = impassable!
	end

	local prevUx, prevUy = bs._ff7fsAiNavUx or goalUx, bs._ff7fsAiNavUy or goalUy
	local startK = lidarCellKey( sx, sy )
	local goalK = lidarCellKey( gx, gy )
	local gScore = { [ startK ] = 0.0 }
	local cameFrom = {}
	local closed = {}
	local open = { { x = sx, y = sy, k = startK, f = math.sqrt( ( gx - sx ) ^ 2 + ( gy - sy ) ^ 2 ) } }

	local bestNode = open[ 1 ]
	local bestH = bestNode.f
	local expansions = 0

	while #open > 0 and expansions < 160 do
		local bestIdx = 1
		local minF = open[ 1 ].f
		for i = 2, #open do
			if open[ i ].f < minF then
				minF = open[ i ].f
				bestIdx = i
			end
		end
		local cur = table.remove( open, bestIdx )
		if not closed[ cur.k ] then
			closed[ cur.k ] = true
			expansions = expansions + 1
			local hCur = math.sqrt( ( gx - cur.x ) ^ 2 + ( gy - cur.y ) ^ 2 )
			if hCur < bestH then
				bestH = hCur
				bestNode = cur
			end
			if cur.k == goalK or hCur <= 1.1 then
				bestNode = cur
				break
			end
			local curG = gScore[ cur.k ] or 0.0
			for _, d in ipairs( ASTAR_DIRS ) do
				local nx, ny = cur.x + d[ 1 ], cur.y + d[ 2 ]
				if math.abs( nx - sx ) <= 20 and math.abs( ny - sy ) <= 20 then
					local nk = lidarCellKey( nx, ny )
					if not closed[ nk ] then
						local stepCost = cellMoveCost( nx, ny )
						if stepCost ~= nil and d[ 1 ] ~= 0 and d[ 2 ] ~= 0 then
							local c1 = cellMoveCost( cur.x + d[ 1 ], cur.y )
							local c2 = cellMoveCost( cur.x, cur.y + d[ 2 ] )
							if c1 == nil or c2 == nil then stepCost = nil end
						end
						if stepCost ~= nil then
							-- Small tie-break bonus along current travel heading so symmetrical detours NEVER flip-flop!
							local headingPen = 0.0
							if cur.k == startK then
								local dLen = d[ 3 ]
								local dotPrev = ( d[ 1 ] / dLen ) * prevUx + ( d[ 2 ] / dLen ) * prevUy
								headingPen = ( 1.0 - dotPrev ) * 0.18
							end
							local ng = curG + d[ 3 ] * stepCost + headingPen
							if gScore[ nk ] == nil or ng < gScore[ nk ] then
								gScore[ nk ] = ng
								cameFrom[ nk ] = cur
								local h = math.sqrt( ( gx - nx ) ^ 2 + ( gy - ny ) ^ 2 )
								open[ #open + 1 ] = { x = nx, y = ny, k = nk, f = ng + h * 1.15 }
							end
						end
					end
				end
			end
		end
	end

	-- Reconstruct forward-ordered waypoint list from start -> bestNode
	if bestNode ~= nil and bestNode.k ~= startK then
		local rev = {}
		local p = bestNode
		while p ~= nil and p.k ~= startK do
			rev[ #rev + 1 ] = p
			p = cameFrom[ p.k ]
		end
		local rLen = #rev
		if rLen >= 1 then
			local wps = {}
			for i = rLen, 1, -1 do
				local node = rev[ i ]
				local _, st, nh = cellMoveCost( node.x, node.y )
				wps[ #wps + 1 ] = {
					gx = node.x, gy = node.y,
					x = ( node.x + 0.5 ) * LIDAR_GRID_CM,
					y = ( node.y + 0.5 ) * LIDAR_GRID_CM,
					state = st, h = nh,
				}
			end
			local aimWp = wps[ ( #wps >= 2 ) and 2 or 1 ]
			local nextWp = wps[ 1 ]
			local wdx, wdy = aimWp.x - myLoc.X, aimWp.y - myLoc.Y
			local wm = math.sqrt( wdx * wdx + wdy * wdy )
			if wm > 5.0 then
				return wdx / wm, wdy / wm, rLen, nextWp.state, nextWp.h, wps
			end
		end
	end

	-- Wall-tangent fallback using live LIDAR rays with heading-continuity bias!
	if scan ~= nil and type( scan.openAngles ) == "table" and #scan.openAngles > 0 then
		local bestS, bux, buy = -1e9, goalUx, goalUy
		for _, r in ipairs( scan.openAngles ) do
			if r.clearM >= 2.6 or r.state == "door" or r.state == "stairs" or r.state == "window" or r.state == "low_prop" or ( r.state ~= "tall_wall" and r.h <= 320 ) then
				local align = r.ux * goalUx + r.uy * goalUy
				local cont = r.ux * prevUx + r.uy * prevUy
				local openBonus = math.min( 10.0, r.clearM ) / 10.0
				local passBonus = ( r.state == "door" or r.state == "stairs" or r.state == "window" ) and 0.72 or 0.0
				local sc = align * 1.30 + openBonus * 1.05 + cont * 0.35 + passBonus
				if sc > bestS then
					bestS = sc
					bux, buy = r.ux, r.uy
				end
			end
		end
		return bux, buy, 1, "clear", 0, nil
	end
	return goalUx, goalUy, 0, "clear", 0, nil
end

local function scanWorldPois( gameState, bs )
	local pois = {}
	local seenUid = {}
	local srcCounts = { focus = 0, near = 0, ui = 0, tbl = 0, town = 0, airdrop = 0 }
	local function addPoi( entry )
		if entry == nil or entry.loc == nil or seenUid[ entry.uid ] then return end
		seenUid[ entry.uid ] = true
		pois[ #pois + 1 ] = entry
	end

	local function classifyFocusType( ft )
		if EStBattleFocusType == nil then return "supply", 1.4 end
		if ft == EStBattleFocusType.ReliefBox or ft == EStBattleFocusType.EventReliefBox then
			return "supply_drop", 14.0
		elseif ft == EStBattleFocusType.TreasureRoom then
			return "treasure", 3.4
		elseif ft == EStBattleFocusType.Locker then
			return "locker", 2.6
		elseif ft == EStBattleFocusType.MoogleBank then
			return "treasure", 2.8
		elseif ft == EStBattleFocusType.RespawnOrnament or ft == EStBattleFocusType.BossMonster
			or ft == EStBattleFocusType.ImitationOrnament or ft == EStBattleFocusType.LaunchTube
			or ft == EStBattleFocusType.ChocoboTimeTrialGate then
			return nil, 0
		end
		return "supply", 1.4
	end

	-- 1) BattleDataStore._battleFocusZoneTable (REAL LIVE MINIMAP SUPPLY DROPS / RELIEF BOXES / TREASURE ROOMS!)
	pcall( function()
		local bDS = ( bs ~= nil ) and ( bs._battleDataStore or ( bs._scene ~= nil and bs._scene._battleDataStore ) ) or nil
		if bDS ~= nil and type( bDS._battleFocusZoneTable ) == "table" then
			for uidKey, z in pairs( bDS._battleFocusZoneTable ) do
				if type( z ) == "table" and z.location ~= nil and not z.isDelete then
					local pType, prio = classifyFocusType( z.focusType )
					if pType ~= nil then
						if pType == "supply_drop" then srcCounts.airdrop = srcCounts.airdrop + 1 end
						srcCounts.focus = srcCounts.focus + 1
						addPoi( {
							uid = "bds_fz_" .. tostring( z.uniqueId or uidKey ),
							loc = FVector( z.location.X, z.location.Y, z.location.Z or 0.0 ),
							hasZ = ( z.location.Z ~= nil and z.location.Z ~= 0 ),
							poiType = pType,
							priority = prio,
						} )
					end
				end
			end
		end
	end )

	-- 1b) OrnamentFocusZones (ReliefBox / EventReliefBox / TreasureRoom / Locker / MoogleBank)
	pcall( function()
		local zones = gameState.OrnamentFocusZones
		if zones == nil then return end
		local function addZone( z )
			if not isValid( z ) then return end
			local loc = z.Location
			if loc == nil then return end
			local pType, prio = classifyFocusType( z.FocusType )
			if pType == nil then return end
			if pType == "supply_drop" then srcCounts.airdrop = srcCounts.airdrop + 1 end
			srcCounts.focus = srcCounts.focus + 1
			addPoi( {
				uid = "fz_" .. tostring( z.UniqueId or ( math.floor( loc.X ) .. "_" .. math.floor( loc.Y ) ) ),
				loc = FVector( loc.X, loc.Y, loc.Z or 0.0 ),
				hasZ = ( loc.Z ~= nil and loc.Z ~= 0 ),
				poiType = pType,
				priority = prio,
			} )
		end
		if zones.Num ~= nil and zones.Get ~= nil then
			for i = 0, zones:Num() - 1 do pcall( addZone, zones:Get( i ) ) end
		elseif type( zones ) == "table" then
			for _, z in pairs( zones ) do pcall( addZone, z ) end
		end
	end )

	-- 1c) Active Battle Missions / Orders picked up from chests (BattleMissionDataStore._normalMissionFocusZone / _extraMissionFocusZone)
	-- Pursue reasonable in-zone mission targets (<=220m) right after Supply Drops & immediate combat!
	pcall( function()
		local mDS = ( bs ~= nil and bs._scene ~= nil ) and bs._scene._battleMissionDataStore or nil
		if mDS == nil then return end
		local function addMissionZones( list, prefix )
			if type( list ) ~= "table" then return end
			for k, z in pairs( list ) do
				if type( z ) == "table" and z.location ~= nil and z.location.X ~= nil and z.location.Y ~= nil then
					srcCounts.focus = srcCounts.focus + 1
					addPoi( {
						uid = prefix .. tostring( k ) .. "_" .. tostring( math.floor( z.location.X ) ) .. "_" .. tostring( math.floor( z.location.Y ) ),
						loc = FVector( z.location.X, z.location.Y, z.location.Z or 0.0 ),
						hasZ = ( z.location.Z ~= nil and z.location.Z ~= 0 ),
						poiType = "mission",
						priority = 6.5,
					} )
				end
			end
		end
		addMissionZones( mDS._normalMissionFocusZone, "mis_n_" )
		addMissionZones( mDS._extraMissionFocusZone, "mis_e_" )
	end )

	-- 2) Live Nearby TreasureBoxes & Supply Drops from BattleNearSignalPresenter's DataStore (~50m radar!)
	pcall( function()
		local pDS = ( bs ~= nil ) and bs._battlePlayerDataStore or nil
		if pDS == nil or type( pDS._nearSignalTypeList ) ~= "table" then return end
		for key, val in pairs( pDS._nearSignalTypeList ) do
			if val ~= nil and isValid( val.causerActor ) then
				local loc = nil
				pcall( function() loc = val.causerActor:K2_GetActorLocation() end )
				if loc ~= nil then
					local pType, prio = "treasure", 3.2
					pcall( function()
						local s = string.lower( tostring( val.causerActor ) )
						if string.find( s, "relief", 1, true ) ~= nil or string.find( s, "airdrop", 1, true ) ~= nil then
							pType, prio = "supply_drop", 14.0
							srcCounts.airdrop = srcCounts.airdrop + 1
						elseif string.find( s, "supplybox", 1, true ) ~= nil or string.find( s, "container", 1, true ) ~= nil then
							pType, prio = "supply_box", 5.2
						end
					end )
					srcCounts.near = srcCounts.near + 1
					addPoi( {
						uid = "ns_" .. tostring( key ),
						loc = FVector( loc.X, loc.Y, loc.Z or 0.0 ),
						hasZ = true,
						poiType = pType,
						priority = prio,
						actor = val.causerActor,
					} )
				end
			end
		end
	end )

	-- 3) BattleUIState live lists (CrashBoxes, Ornaments, PickupItems/DeathBoxes) + TreasureBoxManager + Discovered Loot Classes
	local world = UEDataStore.getWorldContext()
	pcall( function()
		local uiState = UEDataStore.getBattleUIState()
		local function scanActorList( list, pType, prio, prefix, maxCount, counterKey )
			if list == nil then return end
			local added = 0
			local function addItem( a )
				if added >= maxCount or not isValid( a ) then return end
				local loc = nil
				pcall( function() loc = a:K2_GetActorLocation() end )
				if loc == nil then return end
				local effType = pType
				local effPrio = prio
				if prefix == "pick_" or prefix == "cls_pickup_" then
					pcall( function()
						if EStPickupType ~= nil and a.PickupType == EStPickupType.Select then
							effType = "deathbox"
							effPrio = 4.5
						end
					end )
				elseif prefix == "orn_" then
					pcall( function()
						local ot = a.OrnamentType
						local s = string.lower( tostring( a ) )
						if ( EStOrnamentType ~= nil and ( ot == EStOrnamentType.ReliefBox or ot == EStOrnamentType.VariantSpecialReliefBox ) )
							or string.find( s, "relief", 1, true ) ~= nil then
							effType = "supply_drop"
							effPrio = 14.0
							srcCounts.airdrop = srcCounts.airdrop + 1
						elseif ( EStOrnamentType ~= nil and ot == EStOrnamentType.SupplyBox )
							or string.find( s, "supplybox", 1, true ) ~= nil then
							effType = "supply_box"
							effPrio = 5.2
						end
					end )
				end
				added = added + 1
				srcCounts[ counterKey ] = ( srcCounts[ counterKey ] or 0 ) + 1
				addPoi( {
					uid = prefix .. tostring( a ),
					loc = FVector( loc.X, loc.Y, loc.Z or 0.0 ),
					hasZ = true,
					poiType = effType,
					priority = effPrio,
					actor = a,
				} )
			end
			if list.Num ~= nil and list.Get ~= nil then
				for i = 0, list:Num() - 1 do
					if added >= maxCount then break end
					pcall( addItem, list:Get( i ) )
				end
			elseif type( list ) == "table" then
				for _, a in pairs( list ) do
					if added >= maxCount then break end
					pcall( addItem, a )
				end
			end
		end
		if isValid( uiState ) then
			scanActorList( uiState.CrashBoxes, "chest", 2.6, "box_", 16, "ui" )
			scanActorList( uiState.Ornaments, "treasure", 3.2, "orn_", 20, "ui" )
			scanActorList( uiState.PickupItems, "supply", 1.8, "pick_", 24, "ui" )
		end
		if isValid( world ) and StBattleLibrary ~= nil and StBattleLibrary.GetTreasureBoxManager ~= nil then
			local mgr = StBattleLibrary.GetTreasureBoxManager( world )
			if isValid( mgr ) and mgr.SpawnedTreasureBoxs ~= nil then
				scanActorList( mgr.SpawnedTreasureBoxs, "treasure", 3.0, "tbox_", 24, "tbl" )
			end
		end
		if isValid( world ) and bs ~= nil and type( bs._ff7fsDiscoveredLootClasses ) == "table" then
			for _, info in pairs( bs._ff7fsDiscoveredLootClasses ) do
				if info ~= nil and isValid( info.cls ) then
					local okA, actors = pcall( GameplayStatics.GetAllActorsOfClass, world, info.cls, nil )
					if okA and actors ~= nil then
						local isBox = ( info.kind == "box" )
						scanActorList( actors, isBox and "chest" or "supply", isBox and 2.5 or 1.6, "cls_" .. tostring( info.kind ) .. "_", 24, "tbl" )
					end
				end
			end
		end
	end )

	-- 4) Named Midgar Towns / Landmarks (StMapLibrary.GetMinimapLocationInfo) as macro loot destinations!
	pcall( function()
		if not isValid( world ) or StMapLibrary == nil or StMapLibrary.GetMinimapLocationInfo == nil then return end
		local locArr = StMapLibrary.GetMinimapLocationInfo( world )
		if locArr == nil or locArr.Num == nil then return end
		for i = 0, locArr:Num() - 1 do
			local item = locArr:Get( i )
			if item ~= nil and item.MinimapLocationNamePosition ~= nil then
				local p = item.MinimapLocationNamePosition
				srcCounts.town = srcCounts.town + 1
				addPoi( {
					uid = "town_" .. tostring( item.LocationId or i ),
					loc = FVector( p.X, p.Y, p.Z or 0.0 ),
					hasZ = false,
					poiType = "town",
					priority = 0.9,
				} )
			end
		end
	end )

	if bs ~= nil and ( bs._ff7fsBotClock or 0 ) >= ( bs._ff7fsLayaWorldLogNext or 0 ) then
		bs._ff7fsLayaWorldLogNext = ( bs._ff7fsBotClock or 0 ) + 30.0
		pcall( ff7fsLog, string.format( "[LayaWorldScan] total=%d (airdrop=%d focus=%d near=%d ui=%d tbl=%d town=%d)",
			#pois, srcCounts.airdrop, srcCounts.focus, srcCounts.near, srcCounts.ui, srcCounts.tbl, srcCounts.town ) )
	end
	return pois
end

local function isPointInsideSafe( loc, zoneInfo )
	if not zoneInfo.valid or zoneInfo.tgtCenter == nil then return true, 0.0 end
	local d = dist2D( loc, zoneInfo.tgtCenter )
	local margin = zoneInfo.tgtRadiusM * 0.92
	if d <= margin then
		return true, 0.0
	end
	return false, d - margin
end

local function pickSafeDestination( bLoc, zoneInfo )
	if not zoneInfo.valid or zoneInfo.tgtCenter == nil then return bLoc end
	local cx, cy = zoneInfo.tgtCenter.X, zoneInfo.tgtCenter.Y
	local dx, dy = cx - bLoc.X, cy - bLoc.Y
	local mag = math.sqrt( dx * dx + dy * dy )
	if mag < 100.0 then return FVector( cx, cy, bLoc.Z ) end
	-- Aim 40% inside the safe ring rather than dead-center open ground
	local targetRadiusCm = math.max( 400.0, ( zoneInfo.tgtRadiusM * 100.0 ) * 0.55 )
	local moveDist = math.max( 600.0, mag - targetRadiusCm )
	return FVector( bLoc.X + ( dx / mag ) * moveDist, bLoc.Y + ( dy / mag ) * moveDist, bLoc.Z )
end

local function checkHonestPerception( botCtrl, botPawn, player, bLoc, pLoc )
	local trueDistM = dist3D( bLoc, pLoc )
	if trueDistM > 88.0 then
		return false, false, 999.0
	end
	local hasLos = false
	if isValid( botCtrl ) and botCtrl.LineOfSightTo ~= nil then
		pcall( function()
			hasLos = ( botCtrl:LineOfSightTo( player, FVector( 0.0, 0.0, 0.0 ), false ) == true )
		end )
	end
	-- Honest sound hearing: hear footsteps/shots/melee within 15m even behind a wall
	local heard = false
	if not hasLos and trueDistM < 15.0 then
		pcall( function()
			local vel = player.GetVelocity ~= nil and player:GetVelocity() or nil
			local spd = ( vel ~= nil ) and math.sqrt( vel.X * vel.X + vel.Y * vel.Y ) or 0.0
			local firing = ( player.IsGunStateFiring ~= nil and player:IsGunStateFiring() == true )
			local melee = ( player.IsMeleeAttacking ~= nil and player:IsMeleeAttacking() == true )
			if spd > 180.0 or firing or melee or trueDistM < 6.0 then
				heard = true
			end
		end )
	end
	return hasLos, heard, trueDistM
end

local function setBotCrouch( st, botPawn, wantCrouch )
	if st.crouched == wantCrouch then return end
	st.crouched = wantCrouch
	pcall( function()
		if botPawn.CrouchEvent ~= nil then
			botPawn:CrouchEvent()
		end
	end )
end

local function moveSmartNav( st, botCtrl, botPawn, bLoc, destLoc, wantSprint, clock )
	-- If currently executing an anti-stuck creek/wall escape, follow escape vector directly + jump!
	if clock < ( st.escapeUntil or 0 ) then
		pcall( botPawn.AddMovementInput, botPawn, FVector( st.escapeX or 1.0, st.escapeY or 0.0, 0.0 ), 1.0, false )
		return
	end

	local dx, dy = destLoc.X - bLoc.X, destLoc.Y - bLoc.Y
	local mag = math.sqrt( dx * dx + dy * dy )
	if mag < 120.0 then return end
	local ux, uy = dx / mag, dy / mag

	if wantSprint ~= ( st.sprintHeld == true ) then
		st.sprintHeld = wantSprint
		pcall( function() if botPawn.RpcS_SetSprint ~= nil then botPawn:RpcS_SetSprint( wantSprint ) end end )
	end

	-- Face travel direction smoothly when not actively aiming at a live target, and drive via proven AddMovementInput
	if not st.hasLos then
		local yaw = math.deg( math.atan( dy, dx ) )
		pcall( botPawn.K2_SetActorRotation, botPawn, FRotator( 0.0, yaw, 0.0 ), false )
	end
	pcall( botPawn.AddMovementInput, botPawn, FVector( ux, uy, 0.0 ), 1.0, false )

	-- Smart Anti-Stuck: if displacement < 85 cm over 1.3s, break out of creek/wall with jump + perpendicular detour!
	if st.stuckPos == nil then
		st.stuckPos = bLoc
		st.stuckNext = clock + 1.3
	elseif clock >= ( st.stuckNext or 0 ) then
		local sdx = bLoc.X - st.stuckPos.X
		local sdy = bLoc.Y - st.stuckPos.Y
		if ( sdx * sdx + sdy * sdy ) < ( 85.0 * 85.0 ) then
			st.strafeDir = -( st.strafeDir or 1.0 )
			-- 85% perpendicular + 35% backward to climb out of creeks/corners cleanly
			local ex = ( -uy * st.strafeDir ) * 0.85 - ux * 0.35
			local ey = ( ux * st.strafeDir ) * 0.85 - uy * 0.35
			local em = math.sqrt( ex * ex + ey * ey )
			st.escapeX = ex / math.max( 0.01, em )
			st.escapeY = ey / math.max( 0.01, em )
			st.escapeUntil = clock + 1.45
			pcall( function()
				if botPawn.JumpEvent ~= nil then
					botPawn:JumpEvent( true )
					botPawn:JumpEvent( false )
				elseif botPawn.Jump ~= nil then
					botPawn:Jump()
				end
			end )
		end
		st.stuckPos = bLoc
		st.stuckNext = clock + 1.3
	end
end

-----------------------------------------------------
-- Player Autopilot ("BOT ON" in Battle Menu on PC & VR) + PC Multiplayer Companion.
-- Uses Laya's full 9-tactic Battle Royale strategy (honest LOS, HazardZone rotation, Treasure/Locker/Chest
-- looting, ambush, snipe, cover+heal, flank, hunt, attack, retreat) with refined auto-heal & auto-reload!
-----------------------------------------------------
function M.updateAiCompanion( bs, dt, forcePlayerBot )
	local clock = bs._ff7fsBotClock or 0

	if not forcePlayerBot then
		if clock >= ( bs._ff7fsAiCfgNext or 0 ) then
			bs._ff7fsAiCfgNext = clock + 3.0
			bs._ff7fsAiCfgOverride = nil
			local f = io.open( COMPANION_OVERRIDE_FILE, "r" )
			if f ~= nil then
				local txt = ( f:read( "*a" ) or "" ):gsub( "%s+", "" )
				f:close()
				if txt == "1" then
					bs._ff7fsAiCfgOverride = true
				elseif txt == "0" then
					bs._ff7fsAiCfgOverride = false
				end
			end
		end
		if bs._ff7fsAiCfgOverride == false then
			M.cleanupAiCompanion( bs )
			return
		end
	end

	-- Pause combat inputs cleanly while the Battle Options / Pause menu is open so UI clicks never misfire
	local menuOpen = false
	pcall( function()
		if bs._battlePlayerDataStore ~= nil and bs._battlePlayerDataStore._isOpenOption == true then
			menuOpen = true
		elseif WindowManager ~= nil and WindowManager.getInstance ~= nil and WindowManager.getInstance():isRunnning() then
			menuOpen = true
		end
	end )
	if menuOpen then
		M.cleanupAiCompanion( bs )
		return
	end

	local gameState = UEDataStore.getGameState()
	local myPs = UEDataStore.getPlayerState()
	local pc = UEDataStore.getPlayerController()
	local player = ( myPs ~= nil ) and myPs:GetCurrentCharacter() or nil
	if not isValid( gameState ) or not isValid( myPs ) or not isValid( player ) then
		M.cleanupAiCompanion( bs )
		return
	end
	-- Check BattleState: allow Briefing, Departure (Helicopter + Skydive), and Battle!
	local bState = myPs:GetPlayerBattleState()
	local isBriefing = ( bState == EStPlayerBattleState.Briefing )
	local isDeparture = ( bState == EStPlayerBattleState.Departure )
	local isBattle = ( bState == EStPlayerBattleState.Battle )
	if not ( isBriefing or isDeparture or isBattle ) then
		M.cleanupAiCompanion( bs )
		return
	end

	-- Native Map Marker helper: places a real FF7FS waypoint pin ONLY for real committed macro objectives (>=18s cooldown, >=55m shift)
	local function placeLayaMapMarker( worldX, worldY, reason, forceNow )
		if worldX == nil or worldY == nil then return end
		local prev = bs._ff7fsAiLastMarkerLoc
		if not forceNow and prev ~= nil then
			local mdx, mdy = worldX - prev.X, worldY - prev.Y
			if ( mdx * mdx + mdy * mdy ) < ( 5500.0 * 5500.0 ) then return end
			if clock < ( bs._ff7fsAiNextMarkerAt or 0 ) then return end
		end
		bs._ff7fsAiLastMarkerLoc = FVector( worldX, worldY, 0.0 )
		bs._ff7fsAiNextMarkerAt = clock + 18.0
		pcall( function()
			if bs._battleDataStore == nil or bs._battleDataStore._battleMode == EStBattleMode.TutorialBasic then return end
			if SignalUtility == nil or SignalUtility.estimateSignalForPlace == nil or EStTeamSignalType == nil then return end
			local sigH = ( Define and Define.Common and Define.Common.DEFAULT_SIGNAL_HEIGHT ) or 0.0
			local teamSignalInfo = SignalUtility.estimateSignalForPlace( EStTeamSignalType.Place, FVector( worldX, worldY, sigH ) )
			if teamSignalInfo == nil then return end
			local param = {
				location = teamSignalInfo.Location,
				signalType = teamSignalInfo.SignalType,
				teamSignalInfo = teamSignalInfo,
				actionType = Define.InputActionType.SIGNAL,
			}
			bs._battleDataStore:setPreserveSignalInfo( param )
			pcall( ff7fsLog, string.format( "[LayaMapObj] marked (%.0f, %.0f) reason=%s", worldX, worldY, tostring( reason or "obj" ) ) )
		end )
	end

	-- [FF7FS local preservation] Buster Sword priority (user request; the swords only exist with settings.ini
	-- buster_sword on, see BattleSystem ff7fsSpawnBusterSwords). With BOT ON, Laya's first map marker is the
	-- genuine sword (Zack or Cloud) nearest to her when the swords exist; while airborne it is also her drop target.
	-- The marker stays until she arrives (see the arrival check after the tactic overrides). She never uses the sword
	-- (runSmartLooter skips EStOrnamentType.Imitation): the player decides. One sword per match.
	local function pickLayaBusterSwordTarget( fromLoc, airborne )
		if not forcePlayerBot or bs._ff7fsLayaSwordDone or fromLoc == nil then return nil end
		local st = bs._ff7fsLayaSwordTarget
		if st == nil then
			if type( bs._ff7fsBusterSwordGenuine ) ~= "table" then return nil end
			local bestD = nil
			for kind, sword in pairs( bs._ff7fsBusterSwordGenuine ) do
				if isValid( sword ) and sword.bHidden ~= true then
					local sLoc = sword:K2_GetActorLocation()
					local d = dist2D( fromLoc, sLoc )
					if bestD == nil or d < bestD then
						bestD = d
						st = { kind = kind, actor = sword, loc = FVector( sLoc.X, sLoc.Y, sLoc.Z ) }
					end
				end
			end
			if st == nil then return nil end
			bs._ff7fsLayaSwordTarget = st
			bs._ff7fsAiPath = nil
			pcall( ff7fsLog, string.format( "[LayaBusterSword] target %s genuine sword %.0fm away at (%.0f, %.0f, %.0f)",
				st.kind, bestD, st.loc.X, st.loc.Y, st.loc.Z ) )
			placeLayaMapMarker( st.loc.X, st.loc.Y, "BUSTER_SWORD_" .. st.kind, true )
		end
		if airborne and bs._ff7fsAiDropKind ~= "buster_sword" then
			bs._ff7fsAiDropTarget = FVector( st.loc.X, st.loc.Y, 0.0 )
			bs._ff7fsAiDropKind = "buster_sword"
			bs._ff7fsAiHeliMinDistM = 9999.0
		end
		return st
	end

	-- Pick a reachable, high-value landing zone within the helicopter's remaining flight time!
	local function pickHelicopterDropTarget( startLoc, fwdYawDeg, remainSec )
		local mapCenter = nil
		local mapHalfCm = 45000.0
		pcall( function()
			if bs._battleDataStore ~= nil then
				mapCenter = bs._battleDataStore._mapAreaCenterLocation
				if bs._battleDataStore.getOriginalMapAreaSize ~= nil then
					local sz = bs._battleDataStore:getOriginalMapAreaSize()
					if sz ~= nil and sz.X ~= nil and sz.X > 10000.0 then
						mapHalfCm = sz.X * 0.5
					end
				end
			end
		end )
		local cx = ( mapCenter ~= nil ) and mapCenter.X or 0.0
		local cy = ( mapCenter ~= nil ) and mapCenter.Y or 0.0
		local safeMapRadM = ( mapHalfCm * 0.62 ) / 100.0

		local availSec = ( remainSec ~= nil and remainSec > 4.0 ) and ( remainSec - 4.0 ) or 18.0
		local maxReachM = math.max( 160.0, math.min( 360.0, availSec * 16.0 ) )
		local minReachM = 110.0

		local fwdRad = math.rad( fwdYawDeg or 0.0 )
		local fux, fuy = math.cos( fwdRad ), math.sin( fwdRad )

		-- 1) Prefer street-level (z < 2200) high-density TreasureBox clusters or named Midgar Towns within helicopter reach!
		local bestDrop, bestScore = nil, -1e9
		local bestKind = "POI"
		local dropPois = scanWorldPois( gameState, bs )
		for _, poi in ipairs( dropPois ) do
			if poi.loc ~= nil then
				local dM = dist2D( startLoc, poi.loc )
				local dCenterM = math.sqrt( ( poi.loc.X - cx ) ^ 2 + ( poi.loc.Y - cy ) ^ 2 ) / 100.0
				local poiZ = poi.loc.Z or 0.0
				if dM >= minReachM and dM <= maxReachM and dCenterM <= safeMapRadM and poiZ < 2400.0 then
					local ux, uy = ( poi.loc.X - startLoc.X ) / ( dM * 100.0 ), ( poi.loc.Y - startLoc.Y ) / ( dM * 100.0 )
					local align = ux * fux + uy * fuy
					if align > -0.45 then
						-- Count nearby chests within 38m so Laya lands right in a loot-rich street cluster!
						local clusterBonus = 0.0
						if poi.poiType == "treasure" or poi.poiType == "chest" then
							local nearChests = 0
							for _, other in ipairs( dropPois ) do
								if other ~= poi and other.loc ~= nil and ( other.poiType == "treasure" or other.poiType == "chest" ) then
									if dist2D( poi.loc, other.loc ) <= 38.0 then
										nearChests = nearChests + 1
									end
								end
							end
							clusterBonus = math.min( 5.0, nearChests * 1.15 )
						end
						local townBonus = ( poi.poiType == "town" ) and 3.8 or ( ( poi.priority or 1 ) * 2.0 )
						local heightPenalty = ( poiZ > 1500.0 ) and 2.5 or 0.0
						local sc = townBonus + clusterBonus + align * 2.4 - ( dM / maxReachM ) * 1.0 - ( dCenterM / math.max( 1.0, safeMapRadM ) ) * 0.8 - heightPenalty
						if sc > bestScore then
							bestScore = sc
							bestDrop = FVector( poi.loc.X, poi.loc.Y, poiZ )
							bestKind = ( poi.poiType == "town" ) and "TOWN" or ( clusterBonus >= 2.0 and "CLUSTER" or "POI" )
						end
					end
				end
			end
		end
		if bestDrop ~= nil then
			return bestDrop, bestKind
		end

		-- 2) Fallback: pick a reachable point 180-300m inward toward playable map center (biased along flight path)
		local toCx, toCy = cx - startLoc.X, cy - startLoc.Y
		local toCm = math.sqrt( toCx * toCx + toCy * toCy )
		local aimAng = fwdRad
		if toCm > 5000.0 then
			local cAng = math.atan( toCy, toCx )
			local dAng = ( ( cAng - fwdRad + 3.14159 ) % 6.28318 ) - 3.14159
			aimAng = fwdRad + math.max( -1.05, math.min( 1.05, dAng ) ) + ( math.random() - 0.5 ) * 0.45
		else
			aimAng = fwdRad + ( math.random() - 0.5 ) * 0.70
		end
		local distM = math.min( maxReachM * 0.85, 175.0 + math.random() * 115.0 )
		local tx = startLoc.X + math.cos( aimAng ) * distM * 100.0
		local ty = startLoc.Y + math.sin( aimAng ) * distM * 100.0
		-- Clamp strictly inside playable map radius
		local offX, offY = tx - cx, ty - cy
		local offM = math.sqrt( offX * offX + offY * offY ) / 100.0
		if offM > safeMapRadM and offM > 1.0 then
			tx = cx + ( offX / offM ) * safeMapRadM
			ty = cy + ( offY / offM ) * safeMapRadM
		end
		return FVector( tx, ty, 0.0 ), "INWARD_ZONE"
	end

	-- Detect Briefing / Helicopter Ride / Skydive-Glider Landing phases!
	local rideMode = nil
	local rideActor = nil
	local isJumpOff = false
	local isGlider = false
	pcall( function()
		if player.GetRideMode ~= nil then rideMode = player:GetRideMode() end
		if player.GetRideActor ~= nil then rideActor = player:GetRideActor() end
		if player.IsJumpOff ~= nil then isJumpOff = ( player:IsJumpOff() == true ) end
		if player.IsGlider == true then isGlider = true end
	end )
	local inHeliDriver = ( EStRideMode ~= nil and rideMode == EStRideMode.Helicopter_Driver )
	local inHeliPass = ( EStRideMode ~= nil and rideMode == EStRideMode.Helicopter_Passenger )
	local inHeli = inHeliDriver or inHeliPass

	-- Phase 1: Briefing Map (if BOT = ON already, pick and mark the landing spot on the Briefing map!)
	if isBriefing and not inHeli and not isJumpOff then
		if forcePlayerBot and bs._ff7fsAiDropTarget == nil then
			local startPt = nil
			local startDir = 0.0
			pcall( function()
				local bc = StBriefingLibrary and StBriefingLibrary.GetHelicopterRideBriefingComponent and StBriefingLibrary.GetHelicopterRideBriefingComponent( world ) or nil
				if isValid( bc ) then
					local info = bc:GetBriefingInfo( FStHelicopterBriefingInfo() )
					local myIdx = BattleBriefingUtility and BattleBriefingUtility.getBriefingStartPointIndex and BattleBriefingUtility.getBriefingStartPointIndex( world ) or 1
					if info ~= nil and info.StartPoints ~= nil then
						local sp = info.StartPoints[ myIdx ] or info.StartPoints[ 1 ]
						if sp ~= nil and sp.Location ~= nil then
							startPt = sp.Location
							startDir = tonumber( sp.Direction ) or 0.0
						end
					end
				end
			end )
			if startPt ~= nil then
				local dropLoc, dropKind = pickHelicopterDropTarget( startPt, startDir, 24.0 )
				bs._ff7fsAiDropTarget = dropLoc
				bs._ff7fsAiHeliMinDistM = 9999.0
			end
		end
		return
	end

	-- Phase 2: Helicopter Flight & Jump-Off (Departure / Helicopter_Driver / Helicopter_Passenger)
	if inHeli or ( isDeparture and not isJumpOff ) then
		if not forcePlayerBot then
			M.cleanupAiCompanion( bs )
			return
		end
		local veh = isValid( rideActor ) and rideActor or player
		local hLoc = veh:K2_GetActorLocation()
		local hRot = veh:K2_GetActorRotation()
		if hLoc == nil then return end
		local hYaw = ( hRot ~= nil and hRot.Yaw ) or 0.0
		local remainSec = ( bs._battlePlayerDataStore ~= nil and tonumber( bs._battlePlayerDataStore._jumpOffRemainSeconds ) ) or 20.0
		local canJump = ( bs._battlePlayerDataStore ~= nil and bs._battlePlayerDataStore._isBriefingJumpOff == true )
		pickLayaBusterSwordTarget( hLoc, true ) -- [FF7FS local preservation] Buster Sword priority

		if bs._ff7fsAiDropTarget == nil then
			local dropLoc, dropKind = pickHelicopterDropTarget( hLoc, hYaw, remainSec )
			bs._ff7fsAiDropTarget = dropLoc
			bs._ff7fsAiHeliMinDistM = 9999.0
		end

		local drop = bs._ff7fsAiDropTarget
		local dx, dy = drop.X - hLoc.X, drop.Y - hLoc.Y
		local distM = math.sqrt( dx * dx + dy * dy ) / 100.0
		if distM < ( bs._ff7fsAiHeliMinDistM or 9999.0 ) then
			bs._ff7fsAiHeliMinDistM = distM
		end
		local desiredYaw = math.deg( math.atan( dy, dx ) )
		local yawErr = ( ( desiredYaw - hYaw + 180.0 ) % 360.0 ) - 180.0

		local iam = InputActionManager and InputActionManager.getInstance and InputActionManager.getInstance() or nil
		if inHeliDriver and iam ~= nil then
			-- Verified in BattleVehicleActionPresenter.lua: W=+1 forward, A=-1 turn right, A=+1 turn left!
			local turnVal = 0.0
			if math.abs( yawErr ) > 6.0 then
				turnVal = math.max( -1.0, math.min( 1.0, -( yawErr / 32.0 ) ) )
			end
			local fwdVal = ( math.abs( yawErr ) < 75.0 ) and 1.0 or 0.45
			pcall( iam.setAxisValue, iam, "W", fwdVal )
			pcall( iam.setAxisValue, iam, "A", turnVal )
			bs._ff7fsAiAxisHeld = true
		end

		-- Smoothly look ahead toward the flight/drop heading
		pcall( function()
			local camRot = FRotator( -16.0, desiredYaw, 0.0 )
			if isValid( pc ) and pc.SetControlRotation ~= nil then pc:SetControlRotation( camRot ) end
			if isValid( player.SpringArm ) then
				player.SpringArm:K2_SetRelativeRotation( camRot, false, FHitResult(), true )
			end
		end )

		if clock >= ( bs._ff7fsAiHeliLogNext or 0 ) then
			bs._ff7fsAiHeliLogNext = clock + 2.5
			pcall( ff7fsLog, string.format( "[LayaHeli] dist=%.0fm yawErr=%.0f remain=%.1fs canJump=%s driver=%s",
				distM, yawErr, remainSec, tostring( canJump ), tostring( inHeliDriver ) ) )
		end

		-- Jump out right near the marked landing zone (or cleanly before timer runs out)!
		local passedClosest = ( bs._ff7fsAiHeliMinDistM or 9999.0 ) < 135.0 and distM > ( ( bs._ff7fsAiHeliMinDistM or 9999.0 ) + 18.0 )
		local shouldJump = canJump and ( distM <= 88.0 or passedClosest or ( remainSec > 0.1 and remainSec <= 3.2 ) )
		if shouldJump and clock >= ( bs._ff7fsAiJumpTryNext or 0 ) and iam ~= nil then
			bs._ff7fsAiJumpTryNext = clock + 0.8
			pcall( iam.setAxisValue, iam, "W", 0 )
			pcall( iam.setAxisValue, iam, "A", 0 )
			bs._ff7fsAiAxisHeld = false
			if Define and Define.InputActionType and Define.InputActionType.LEAVE_VEHICLE then
				pcall( iam.sendActionEvent, iam, Define.InputActionType.LEAVE_VEHICLE, EInputEvent.IE_Pressed )
				pcall( ff7fsLog, string.format( "[LayaHeli] JUMP_OFF! dist=%.0fm remain=%.1fs passed=%s",
					distM, remainSec, tostring( passedClosest ) ) )
				emitTeleEvent( bs, "HELI_JUMP", string.format( "dist=%.0fm remain=%.1fs", distM, remainSec ), {
					dist_m = round1( distM ), remain_s = round1( remainSec ),
					x = math.floor( hLoc.X ), y = math.floor( hLoc.Y ), z = math.floor( hLoc.Z ),
					drop_x = math.floor( drop.X ), drop_y = math.floor( drop.Y ),
				} )
				bs._ff7fsAiWasAirborne = true
			end
		end
		return
	end

	-- Phase 3: Skydive & Glider Precision Landing onto the marked Drop Target!
	if isJumpOff or isGlider then
		if not forcePlayerBot then
			M.cleanupAiCompanion( bs )
			return
		end
		local myLocAir = player:K2_GetActorLocation()
		if myLocAir == nil then return end
		pickLayaBusterSwordTarget( myLocAir, true ) -- [FF7FS local preservation] Buster Sword priority
		if bs._ff7fsAiDropTarget == nil then
			local ar = player:K2_GetActorRotation()
			local yaw0 = ( ar ~= nil and ar.Yaw ) or 0.0
			local dropLoc, dropKind = pickHelicopterDropTarget( myLocAir, yaw0, 12.0 )
			bs._ff7fsAiDropTarget = dropLoc
		end
		local drop = bs._ff7fsAiDropTarget
		local dx, dy = drop.X - myLocAir.X, drop.Y - myLocAir.Y
		local dM = math.sqrt( dx * dx + dy * dy ) / 100.0
		local desiredYaw = math.deg( math.atan( dy, dx ) )
		local curYaw = desiredYaw
		pcall( function()
			local ar = player:K2_GetActorRotation()
			if ar ~= nil and ar.Yaw ~= nil then curYaw = ar.Yaw end
		end )
		local diff = ( ( desiredYaw - curYaw + 180.0 ) % 360.0 ) - 180.0
		local yaw = curYaw + diff * math.min( 1.0, ( dt or 0.033 ) * 7.5 )

		-- Dynamic glide/dive pitch: glide flat when far, dive steeply directly onto the pin when close!
		local divePitch = ( dM > 65.0 ) and -10.0 or ( ( dM > 18.0 ) and -30.0 or -55.0 )
		local fwdThrust = ( dM > 18.0 ) and 1.0 or ( ( dM > 5.0 ) and 0.55 or 0.0 )
		local rot = FRotator( divePitch, yaw, 0.0 )
		pcall( function()
			if isValid( pc ) and pc.SetControlRotation ~= nil then pc:SetControlRotation( rot ) end
			player:K2_SetActorRotation( FRotator( 0.0, yaw, 0.0 ), false )
			player.ActorDirection = yaw
			player.GoalActorYaw = yaw
			if isValid( player.SpringArm ) then
				player.SpringArm:K2_SetRelativeRotation( rot, false, FHitResult(), true )
			end
			if bs._ff7fsVrFpActive then
				bs._ff7fsVrPrevCtrlYaw = yaw
				bs._ff7fsVrPrevBodyYaw = yaw
			end
		end )
		local iam = InputActionManager and InputActionManager.getInstance and InputActionManager.getInstance() or nil
		if iam ~= nil then
			pcall( iam.setAxisValue, iam, "W", fwdThrust )
			pcall( iam.setAxisValue, iam, "A", 0 )
			bs._ff7fsAiAxisHeld = true
		end
		if fwdThrust > 0.05 and dM > 1.0 then
			pcall( player.AddMovementInput, player, FVector( dx / ( dM * 100.0 ), dy / ( dM * 100.0 ), 0.0 ), fwdThrust, false )
		end
		-- Open glider early if still >55m horizontally from the marked spot and glider is ready
		if dM > 55.0 and not isGlider then
			pcall( function()
				if player.CanGlider ~= nil and player:CanGlider() == true and player.ChangeGlider ~= nil then
					player:ChangeGlider( true )
				end
			end )
		end
		if clock >= ( bs._ff7fsAiDiveLogNext or 0 ) then
			bs._ff7fsAiDiveLogNext = clock + 2.0
			pcall( ff7fsLog, string.format( "[LayaSkydive] dist=%.0fm z=%.0f pitch=%.0f glider=%s",
				dM, myLocAir.Z, divePitch, tostring( isGlider ) ) )
		end
		return
	end

	-- Transitioned cleanly to grounded Battle: release any lingering W/A flight axes once (do NOT cancel active ground wall-climb!)
	if bs._ff7fsAiWasAirborne then
		bs._ff7fsAiWasAirborne = false
		local lLoc = player:K2_GetActorLocation()
		local lDist = ( lLoc ~= nil and bs._ff7fsAiDropTarget ~= nil ) and dist2D( lLoc, bs._ff7fsAiDropTarget ) or -1
		emitTeleEvent( bs, "LANDED", string.format( "dropErr=%.1fm z=%.0f", lDist, lLoc and lLoc.Z or 0 ), {
			drop_err_m = round1( lDist ),
			x = lLoc and math.floor( lLoc.X ) or 0,
			y = lLoc and math.floor( lLoc.Y ) or 0,
			z = lLoc and math.floor( lLoc.Z ) or 0,
		} )
	end
	if bs._ff7fsAiAxisHeld and bs._ff7fsAiClimbStart == nil then
		bs._ff7fsAiAxisHeld = false
		pcall( function()
			local iam = InputActionManager and InputActionManager.getInstance and InputActionManager.getInstance() or nil
			if iam ~= nil then
				iam:setAxisValue( "W", 0 )
				iam:setAxisValue( "A", 0 )
			end
		end )
	end

	local arr = gameState.PlayerArray
	if arr == nil then return end
	local myLoc = player:K2_GetActorLocation()
	if myLoc == nil then return end
	local myTeamId = myPs.TeamId
	local myHp = readHpPct( player )

	-- Instant Under-Fire / Damage-Taken Detector: if shot in the back, immediately trigger 360-deg threat reaction!
	local tookDamageNow = false
	if bs._ff7fsAiPrevHp ~= nil and myHp < ( bs._ff7fsAiPrevHp - 0.5 ) then
		tookDamageNow = true
		bs._ff7fsAiUnderFireUntil = clock + 4.5
		bs._ff7fsAiNextPoll = 0
		bs._ff7fsAiHealingUntil = nil -- if interrupted by damage, allow immediate re-evaluation
		bs._ff7fsAiOpeningBoxUntil = nil
	end
	bs._ff7fsAiPrevHp = myHp
	local underFire = ( clock < ( bs._ff7fsAiUnderFireUntil or 0 ) )

	-- Share HazardZone & World POIs cache with updateEnemyBots (or refresh if running as client/guest)
	if clock >= ( bs._ff7fsLayaWorldScanNext or 0 ) then
		bs._ff7fsLayaWorldScanNext = clock + 2.0
		bs._ff7fsLayaZoneInfo = readZoneInfo( gameState )
		bs._ff7fsLayaPois = scanWorldPois( gameState, bs )
	end
	local zoneInfo = bs._ff7fsLayaZoneInfo or { valid = false }
	local pois = bs._ff7fsLayaPois or {}
	bs._ff7fsAiVisitedPois = bs._ff7fsAiVisitedPois or {}
	local insideSafe, zoneDistM = isPointInsideSafe( myLoc, zoneInfo )
	local outsideSafe = ( not insideSafe )

	local otherHumans = 0
	local allyChar, allyDistM, allyHp = nil, 9999.0, 100.0
	local enemyChar, enemyDistM, enemyHp, enemyHasLos, enemyIsHuman, enemyIsMonster = nil, 9999.0, 100.0, false, false, false
	local attackerChar, attackerDistM, attackerHp, attackerIsHuman, attackerIsMonster, attackerScore = nil, 9999.0, 100.0, false, false, -1e9

	local function inspectPs( ps )
		if not isValid( ps ) or ps == myPs then return end
		local isBot = false
		pcall( function() if ps.bIsABot == true then isBot = true end end )
		if not isBot then otherHumans = otherHumans + 1 end
		local ch = nil
		pcall( function() ch = ps:GetCurrentCharacter() end )
		if not isValid( ch ) then return end
		local hidden = false
		pcall( function() hidden = ( ch.bHidden == true ) end )
		if hidden then return end
		local hpPct = readHpPct( ch )
		if hpPct <= 0.5 then return end
		local loc = ch:K2_GetActorLocation()
		if loc == nil then return end
		local dM = dist3D( loc, myLoc )

		if ps.TeamId == myTeamId then
			if not isBot and dM < allyDistM then
				allyChar, allyDistM, allyHp = ch, dM, hpPct
			end
		else
			-- Honest perception: LineOfSightTo + close sound (<16m) + 360-deg under-fire bullet-direction awareness (<95m)!
			local hasLos, heard, firingAtUs = false, false, false
			if dM <= 95.0 then
				if isValid( pc ) and pc.LineOfSightTo ~= nil then
					pcall( function()
						hasLos = ( pc:LineOfSightTo( ch, FVector( 0.0, 0.0, 0.0 ), false ) == true )
					end )
				end
				pcall( function()
					if ch.IsGunStateFiring ~= nil and ch:IsGunStateFiring() == true then firingAtUs = true end
				end )
				if not hasLos and math.abs( loc.Z - myLoc.Z ) <= 380.0 and ( dM < 16.0 or ( firingAtUs and dM < 60.0 ) ) then
					heard = true
				end
				-- Track most probable attacker when taking shots from behind!
				if underFire then
					local sc = ( firingAtUs and 60.0 or 0.0 ) + ( ( not isBot ) and 30.0 or 0.0 ) + ( hasLos and 25.0 or 0.0 ) - dM
					if sc > attackerScore then
						attackerScore = sc
						attackerChar, attackerDistM, attackerHp, attackerIsHuman, attackerIsMonster = ch, dM, hpPct, ( not isBot ), false
					end
				end
			end
			if hasLos or heard then
				local prefer = false
				if enemyChar == nil then
					prefer = true
				elseif hasLos and not enemyHasLos then
					prefer = true
				elseif hasLos == enemyHasLos then
					-- Prioritize real human threats if within dangerous range (<50m), else nearest
					local curDanger = ( enemyIsHuman and enemyDistM < 50.0 )
					local newDanger = ( ( not isBot ) and dM < 50.0 )
					if newDanger and not curDanger then
						prefer = true
					elseif newDanger == curDanger and dM < enemyDistM then
						prefer = true
					end
				end
				if prefer then
					enemyChar, enemyDistM, enemyHp, enemyHasLos, enemyIsHuman, enemyIsMonster = ch, dM, hpPct, hasLos, ( not isBot ), false
				end
			end
		end
	end

	if arr.Num ~= nil and arr.Get ~= nil then
		for i = 0, arr:Num() - 1 do pcall( inspectPs, arr:Get( i ) ) end
	elseif type( arr ) == "table" then
		for _, ps in pairs( arr ) do pcall( inspectPs, ps ) end
	end

	-- ALSO scan live Monsters (Shinra Soldiers, Hounds, Sweeper, Bombs, Scorpions) & Enemy Summons!
	-- Without this, Laya was completely blind to PvE monsters attacking her in Midgar towns!
	local function inspectMonsterActor( mob, isSummon )
		if not isValid( mob ) then return end
		local hidden = false
		pcall( function() hidden = ( mob.bHidden == true ) end )
		if hidden then return end
		if isSummon then
			local sameTeam = false
			pcall( function()
				if mob.TeamId ~= nil and mob.TeamId == myTeamId then sameTeam = true end
			end )
			if sameTeam then return end
		end
		local hpPct = readHpPct( mob )
		if hpPct <= 0.5 then return end
		local loc = nil
		pcall( function() loc = mob:K2_GetActorLocation() end )
		if loc == nil then return end
		local dM = dist3D( loc, myLoc )
		local maxMobRange = underFire and 52.0 or 32.0
		if dM > maxMobRange then return end
		local hasLos = false
		if isValid( pc ) and pc.LineOfSightTo ~= nil then
			pcall( function()
				hasLos = ( pc:LineOfSightTo( mob, FVector( 0.0, 0.0, 0.0 ), false ) == true )
			end )
		end
		-- Close-range monsters (<16m) are ALWAYS detected and treated as live threats so Laya fights back immediately!
		local closeThreat = ( dM < 16.0 )
		if underFire then
			local sc = ( hasLos and 35.0 or 0.0 ) + ( closeThreat and 45.0 or 0.0 ) - dM
			if sc > attackerScore then
				attackerScore = sc
				attackerChar, attackerDistM, attackerHp, attackerIsHuman, attackerIsMonster = mob, dM, hpPct, false, true
			end
		end
		if hasLos or closeThreat then
			-- Fight monsters when no closer/dangerous rival player is already engaged, OR when monster is right on top of us (<10m)
			local rivalBusy = ( enemyChar ~= nil and not enemyIsMonster and enemyHasLos and enemyDistM < 32.0 )
			if ( not rivalBusy ) or ( dM < 9.0 and enemyDistM > 14.0 ) then
				if enemyChar == nil or ( enemyIsMonster and dM < enemyDistM ) or ( not enemyHasLos and hasLos ) or ( dM < 10.0 and enemyDistM > 14.0 ) then
					enemyChar, enemyDistM, enemyHp, enemyHasLos, enemyIsHuman, enemyIsMonster = mob, dM, hpPct, ( hasLos or dM < 12.0 ), false, true
				end
			end
		end
	end
	pcall( function()
		local mList = myPs.MonstersInBattle
		if mList ~= nil then
			if mList.Num ~= nil and mList.Get ~= nil then
				for i = 0, mList:Num() - 1 do pcall( inspectMonsterActor, mList:Get( i ), false ) end
			elseif type( mList ) == "table" then
				for _, m in pairs( mList ) do pcall( inspectMonsterActor, m, false ) end
			end
		end
		local sList = myPs.SummonCharactersInBattle
		if sList ~= nil then
			if sList.Num ~= nil and sList.Get ~= nil then
				for i = 0, sList:Num() - 1 do pcall( inspectMonsterActor, sList:Get( i ), true ) end
			elseif type( sList ) == "table" then
				for _, s in pairs( sList ) do pcall( inspectMonsterActor, s, true ) end
			end
		end
	end )

	-- If shot/hit from behind or attacked by an unseen monster/player, immediately spin around and lock onto the attacker!
	if underFire and ( not enemyHasLos ) and attackerChar ~= nil then
		enemyChar, enemyDistM, enemyHp, enemyHasLos, enemyIsHuman, enemyIsMonster = attackerChar, attackerDistM, attackerHp, true, attackerIsHuman, attackerIsMonster
		if tookDamageNow then
			local relAng = 0
			pcall( function()
				local al = attackerChar:K2_GetActorLocation()
				local ar = player:K2_GetActorRotation()
				if al ~= nil and ar ~= nil then
					local toA = math.deg( math.atan( al.Y - myLoc.Y, al.X - myLoc.X ) )
					relAng = ( ( toA - ar.Yaw + 180.0 ) % 360.0 ) - 180.0
				end
			end )
			local atkTag = enemyIsHuman and "HUMAN" or ( enemyIsMonster and "MONSTER" or "NPC" )
			pcall( ff7fsLog, string.format( "[LayaPlayerBot] UNDER_FIRE! turning to %s attacker at %.1fm ang=%.0f (myHp=%.0f%%)",
				atkTag, enemyDistM, relAng, myHp ) )
			emitTeleEvent( bs, "UNDER_FIRE", string.format( "%s d=%.1fm ang=%.0f hp=%.0f%%",
				atkTag, enemyDistM, relAng, myHp ), {
				human = enemyIsHuman, monster = enemyIsMonster, dist_m = round1( enemyDistM ), rel_ang = math.floor( relAng + 0.5 ),
				hp = math.floor( myHp + 0.5 ), from_behind = ( math.abs( relAng ) > 95.0 ),
			} )
		end
	elseif tookDamageNow then
		emitTeleEvent( bs, "DAMAGE_TAKEN", string.format( "hp=%.0f%% zoneOut=%s enemyLos=%s mob=%s d=%.1fm",
			myHp, tostring( outsideSafe ), tostring( enemyHasLos ), tostring( enemyIsMonster ), enemyDistM ), {
			hp = math.floor( myHp + 0.5 ), zone_out = outsideSafe, enemy_los = enemyHasLos, monster = enemyIsMonster, dist_m = round1( enemyDistM ),
		} )
	end

	if not forcePlayerBot and bs._ff7fsAiCfgOverride ~= true and otherHumans == 0 then
		M.cleanupAiCompanion( bs )
		return
	end

	if enemyChar ~= nil then
		local el = enemyChar:K2_GetActorLocation()
		if el ~= nil then
			bs._ff7fsAiLastSeenPos = FVector( el.X, el.Y, el.Z )
			bs._ff7fsAiLastSeenAt = clock
		end
	end

	local ammo, reserveAmmo, hasPotion, hasGun, bothGunsFull, activeIsGun, wantGunSlot = 0, 0, false, false, false, false, nil
	local bestHealItemId, bestHealSlot = nil, nil
	pcall( function()
		local invDS = ( bs._scene ~= nil ) and bs._scene._battleInventoryDataStore or nil
		if invDS ~= nil then
			local pGun = invDS._primaryGunData
			local sGun = invDS._secondaryGunData
			local pHas = ( pGun ~= nil and pGun.rawData ~= nil )
			local sHas = ( sGun ~= nil and sGun.rawData ~= nil )
			bothGunsFull = pHas and sHas
			local pMag = tonumber( invDS._primaryGunAmmoCount ) or 0
			local pRes = tonumber( invDS._primaryGunInventoryAmmoCount ) or 0
			local sMag = tonumber( invDS._secondaryGunAmmoCount ) or 0
			local sRes = tonumber( invDS._secondaryGunInventoryAmmoCount ) or 0
			local pUsable = pHas and ( ( pMag + pRes ) > 0 )
			local sUsable = sHas and ( ( sMag + sRes ) > 0 )
			hasGun = pUsable or sUsable
			activeIsGun = ( invDS._isCurrentWeaponGun == true )
			local eq = invDS._equipmentType
			local isPri = ( EEquipmentType ~= nil and eq == EEquipmentType.PrimaryWeapon ) or ( eq == 1 )
			local isSec = ( EEquipmentType ~= nil and eq == EEquipmentType.SecondaryWeapon ) or ( eq == 2 )
			if isPri and pHas then
				ammo = pMag
				reserveAmmo = pRes
			elseif isSec and sHas then
				ammo = sMag
				reserveAmmo = sRes
			elseif pUsable then
				ammo = pMag
				reserveAmmo = pRes
			elseif sUsable then
				ammo = sMag
				reserveAmmo = sRes
			end
			-- Choose which gun slot should be equipped (prefer higher rarity usable gun!)
			if pUsable and sUsable then
				local pR = tonumber( pGun.rarity ) or 1
				local sR = tonumber( sGun.rarity ) or 1
				if ( pMag > 0 and sMag == 0 ) or ( pR >= sR and pMag > 0 ) then
					wantGunSlot = "primary"
				elseif sMag > 0 then
					wantGunSlot = "secondary"
				else
					wantGunSlot = ( pR >= sR ) and "primary" or "secondary"
				end
			elseif pUsable then
				wantGunSlot = "primary"
			elseif sUsable then
				wantGunSlot = "secondary"
			end
			-- Find best available healing item & its exact consume slot index for BattleInventoryUtility.consumeItem()!
			if type( invDS._consumeItemAmount ) == "table" and type( invDS._consumeItemSlots ) == "table" then
				local bestHealScore = 0
				for slotIdx, itemId in pairs( invDS._consumeItemSlots ) do
					local cnt = tonumber( invDS._consumeItemAmount[ itemId ] ) or 0
					if itemId ~= nil and cnt > 0 then
						local sc = 0
						if itemId == 61301000 then sc = 300 -- Mega-Potion
						elseif itemId == 61201000 then sc = 200 -- Hi-Potion
						elseif itemId == 61101000 then sc = 100 -- Potion
						elseif BattleInventoryUtility and BattleInventoryUtility.getConsumeItemAffectValue then
							local okV, val = pcall( BattleInventoryUtility.getConsumeItemAffectValue, itemId )
							if okV and tonumber( val ) ~= nil and tonumber( val ) > 0 then
								sc = tonumber( val )
							end
						end
						if sc > bestHealScore then
							bestHealScore = sc
							bestHealItemId = itemId
							bestHealSlot = slotIdx
						end
					end
				end
				if bestHealItemId ~= nil then hasPotion = true end
			end
		end
	end )

	-- When low HP without potions or unarmed without a gun, expand loot search radius and prioritize same-floor chests/deathboxes/items!
	local needHealLoot = ( myHp < 72.0 and not hasPotion )
	local needGearLoot = ( not hasGun ) or needHealLoot
	local maxPoiSearch = needGearLoot and 320.0 or 245.0
	local bestPoi, bestPoiDist = nil, maxPoiSearch
	local prevFocusUid = bs._ff7fsAiPoiFocusUid
	local hasNearbySupplyDrop = false
	for _, poi in ipairs( pois ) do
		local visUntil = bs._ff7fsAiVisitedPois[ poi.uid ] or 0
		if clock >= visUntil then
			local poiSafe = isPointInsideSafe( poi.loc, zoneInfo )
			if poiSafe or not zoneInfo.valid then
				local pd = dist2D( myLoc, poi.loc )
				-- Skip macro "town" center if already inside (<28m), and skip ground "supply" junk if already armed with 2 loaded guns!
				if poi.poiType == "town" and pd < 28.0 then
					bs._ff7fsAiVisitedPois[ poi.uid ] = clock + 120.0
				elseif poi.poiType == "supply" and bothGunsFull and ( ammo + reserveAmmo ) > 25 and not needHealLoot
					and clock >= ( bs._ff7fsAiRecentBoxVacuumUntil or 0 ) then
					-- Don't loop around our own dropped weapons on the floor!
				elseif pd < maxPoiSearch or ( poi.poiType == "supply_drop" and pd <= 420.0 ) then
					local prioBoost = ( poi.priority or 1.0 )
					-- TOP PRIORITY: Supply Drops (AirDrops / ReliefBoxes) within 380m UNCONDITIONALLY beat normal chests & patrols!
					if poi.poiType == "supply_drop" and pd <= 380.0 then
						prioBoost = 95.0
						hasNearbySupplyDrop = true
					elseif poi.poiType == "mission" and pd <= 220.0 then
						-- Active Battle Order / Mission within reasonable distance inside safe zone!
						prioBoost = 6.8
					end
					if needHealLoot and ( poi.poiType == "treasure" or poi.poiType == "chest" or poi.poiType == "deathbox" or poi.poiType == "supply_box" ) then
						prioBoost = prioBoost + 3.2
					elseif myHp < 75.0 and pd <= 38.0 and ( poi.poiType == "treasure" or poi.poiType == "chest" or poi.poiType == "supply_box" ) then
						prioBoost = prioBoost + 2.0
					end
					if ( not hasGun ) and ( poi.poiType == "supply" or poi.poiType == "treasure" or poi.poiType == "chest" or poi.poiType == "deathbox" or poi.poiType == "supply_box" ) then
						prioBoost = prioBoost + 1.8
					end
					-- Strongly prefer same-floor chests/items (penalize different floors >3.5m vertically so she doesn't climb walls endlessly!)
					if poi.poiType ~= "supply_drop" and poi.hasZ ~= false and poi.loc.Z ~= nil then
						local vGap = math.abs( poi.loc.Z - myLoc.Z )
						if vGap > 350.0 then
							prioBoost = prioBoost * 0.28
						elseif vGap < 180.0 then
							prioBoost = prioBoost * 1.45
						end
					end
					-- Strongly prefer real tangible loot/chests over macro town markers!
					if poi.poiType == "town" then
						prioBoost = 0.35
					end
					-- Strong destination hysteresis (2.2x stickiness on current POI so she commits all the way instead of changing targets!)
					if prevFocusUid ~= nil and poi.uid == prevFocusUid then
						prioBoost = prioBoost * 2.20
					end
					local eff = pd / math.max( 0.15, prioBoost )
					if eff < bestPoiDist then
						bestPoi = poi
						bestPoiDist = eff
					end
				end
			end
		end
	end
	local poiDistM = ( bestPoi ~= nil ) and dist2D( myLoc, bestPoi.loc ) or 999.0

	-- Per-POI unreachable timeout: if chasing the same chest/item for >10s without progress OR >18s total without arriving, blacklist it & move on!
	if bestPoi ~= nil then
		if bs._ff7fsAiPoiFocusUid ~= bestPoi.uid then
			bs._ff7fsAiPoiFocusUid = bestPoi.uid
			bs._ff7fsAiPoiFocusAt = clock
			bs._ff7fsAiPoiFirstAt = clock
			bs._ff7fsAiPoiStartDist = poiDistM
			bs._ff7fsAiPoiMinDist = poiDistM
			bs._ff7fsAiPoiArriveAt = nil
		else
			if poiDistM < ( bs._ff7fsAiPoiMinDist or 999.0 ) - 2.5 then
				bs._ff7fsAiPoiMinDist = poiDistM
				bs._ff7fsAiPoiFocusAt = clock -- made real progress, extend progress timer
			end
			local maxTravelT = math.max( 24.0, ( bs._ff7fsAiPoiStartDist or poiDistM ) / 2.2 + 12.0 )
			local noProgress = poiDistM > 2.4 and ( clock - ( bs._ff7fsAiPoiFocusAt or clock ) ) > 10.0
			local totalExpired = poiDistM > 2.4 and ( clock - ( bs._ff7fsAiPoiFirstAt or clock ) ) > maxTravelT
			if noProgress or totalExpired then
				bs._ff7fsAiVisitedPois[ bestPoi.uid ] = clock + 160.0
				bs._ff7fsAiPoiFocusUid = nil
				pcall( ff7fsLog, string.format( "[LayaLoot] SKIP_UNREACHABLE poi=%s dist=%.1fm", tostring( bestPoi.uid ), poiDistM ) )
				bestPoi = nil
				poiDistM = 999.0
			end
		end
	else
		bs._ff7fsAiPoiFocusUid = nil
		bs._ff7fsAiPoiArriveAt = nil
	end

	-- Use cooperative "ally" mode if a human teammate is on our team, else full 9-tactic Battle Royale "enemy" brain!
	local role = ( allyChar ~= nil ) and "ally" or "enemy"
	if bs._ff7fsAiActiveRole ~= role then
		bs._ff7fsAiActiveRole = role
		bs._ff7fsAiTactic = ( role == "ally" ) and "follow" or nil
		pcall( ff7fsLog, "[LayaPlayerBot] Active role=" .. role .. " forced=" .. tostring( forcePlayerBot == true ) )
	end

	if clock >= ( bs._ff7fsAiNextPoll or 0 ) and not bs._ff7fsAiInFlight then
		bs._ff7fsAiNextPoll = clock + 1.0
		if ConnectionManager and ConnectionManager.getInstance then
			bs._ff7fsAiInFlight = true
			local lastSeenAge = ( bs._ff7fsAiLastSeenAt ~= nil ) and ( clock - bs._ff7fsAiLastSeenAt ) or 999.0
			local lastSeenDist = ( bs._ff7fsAiLastSeenPos ~= nil ) and dist2D( myLoc, bs._ff7fsAiLastSeenPos ) or 999.0
			local payload = {
				role = role,
				hp = math.floor( myHp + 0.5 ),
				player_hp = enemyHasLos and math.floor( enemyHp + 0.5 ) or 100,
				ally_hp = math.floor( allyHp + 0.5 ),
				ally_dist_m = math.floor( allyDistM * 10.0 + 0.5 ) / 10.0,
				enemy_dist_m = math.floor( ( enemyHasLos and enemyDistM or 999.0 ) * 10.0 + 0.5 ) / 10.0,
				has_los = ( enemyHasLos == true ),
				enemy_is_human = ( enemyIsHuman == true ),
				under_fire = underFire,
				has_gun = hasGun,
				last_seen_age_s = math.floor( lastSeenAge * 10.0 + 0.5 ) / 10.0,
				last_seen_dist_m = math.floor( lastSeenDist * 10.0 + 0.5 ) / 10.0,
				outside_safe = outsideSafe,
				zone_shrinking = ( zoneInfo.shrinking == true ),
				zone_wait_s = math.floor( ( zoneInfo.waitSec or 999.0 ) + 0.5 ),
				zone_dist_m = math.floor( zoneDistM + 0.5 ),
				poi_dist_m = math.floor( poiDistM + 0.5 ),
				poi_type = ( bestPoi ~= nil ) and bestPoi.poiType or "none",
				ammo = ammo,
				has_potion = hasPotion,
				style = "hunter",
			}
			pcall( function()
				ConnectionManager.getInstance():requestAiDecision( payload, function( ok, parsed )
					bs._ff7fsAiInFlight = false
					if ok and type( parsed ) == "table" and type( parsed.tactic ) == "string" and #parsed.tactic > 0 then
						if bs._ff7fsAiTactic ~= parsed.tactic then
							if M.notifyActivity ~= nil then M.notifyActivity( 2.8, true ) end
							pcall( ff7fsLog, string.format( "[LayaPlayerBot] tactic=%s los=%s human=%s underFire=%s hp=%d%% pot=%s poi=%s(%.0fm)",
								parsed.tactic, tostring( payload.has_los ), tostring( payload.enemy_is_human ),
								tostring( payload.under_fire ), payload.hp, tostring( payload.has_potion ),
								payload.poi_type, payload.poi_dist_m ) )
							emitTeleEvent( bs, "TACTIC_CHANGE",
								string.format( "%s->%s los=%s hum=%s hp=%d%% poi=%s(%.0fm)",
									tostring( bs._ff7fsAiTactic or "none" ), parsed.tactic,
									tostring( payload.has_los ), tostring( payload.enemy_is_human ),
									payload.hp, payload.poi_type, payload.poi_dist_m ),
								{ prev = bs._ff7fsAiTactic or "none", next = parsed.tactic, hp = payload.hp,
								  los = payload.has_los, human = payload.enemy_is_human, under_fire = payload.under_fire,
								  poi = payload.poi_type, poi_m = payload.poi_dist_m } )
						end
						bs._ff7fsAiTactic = parsed.tactic
					end
				end )
			end )
		end
	end

	local tactic = bs._ff7fsAiTactic
	if tactic == nil then
		if role == "ally" then
			tactic = "follow"
		elseif outsideSafe and zoneInfo.shrinking then
			tactic = "rotate_zone"
		elseif enemyHasLos then
			tactic = ( enemyDistM < 10.0 ) and "attack" or "flank"
		elseif bestPoi ~= nil then
			tactic = "loot"
		else
			tactic = "ambush"
		end
	end

	local function getNavData()
		if isValid( bs._ff7fsAiNavData ) then return bs._ff7fsAiNavData end
		local navData = bs._ff7fsSnapNavData
		if not isValid( navData ) then
			pcall( function()
				if StBattleLibrary ~= nil and StBattleLibrary.GetBotManager ~= nil then
					local mgr = StBattleLibrary.GetBotManager( world )
					if isValid( mgr ) and mgr.BotBalancer ~= nil and isValid( mgr.BotBalancer.RecastNavMeshBot ) then
						navData = mgr.BotBalancer.RecastNavMeshBot
					end
				end
			end )
		end
		if not isValid( navData ) then
			pcall( function()
				navData = import( "GameplayStatics" ).GetActorOfClass( world, import( "StRecastNavMeshBot" ) )
			end )
		end
		if not bs._ff7fsAiNavLogged then
			bs._ff7fsAiNavLogged = true
			local navCls = import( "NavigationSystemV1" )
			local okSelf = isValid( navData ) and projectNavPoint( world, navCls, navData, myLoc, FVector( 120.0, 120.0, 300.0 ) ) or false
			pcall( ff7fsLog, "[LayaNavInit] navData=" .. tostring( navData ) .. " valid=" .. tostring( isValid( navData ) ) .. " selfOnNav=" .. tostring( okSelf ) )
		end
		bs._ff7fsAiNavData = navData
		return navData
	end

	-- 100% crash-safe 8-direction NavMesh probe (uses ONLY proven K2_ProjectPointToNavigation):
	-- finds open corridors, avoids basement walls/corners, and actively climbs stairs/ramps when going up or escaping!
	local function chooseNavGuidedDir( destLoc, wantClimbUp )
		local rawDx, rawDy = destLoc.X - myLoc.X, destLoc.Y - myLoc.Y
		local rawMag = math.sqrt( rawDx * rawDx + rawDy * rawDy )
		if rawMag < 1.0 then return 1.0, 0.0, false end
		local goalUx, goalUy = rawDx / rawMag, rawDy / rawMag
		local goalDz = ( destLoc.Z or myLoc.Z ) - myLoc.Z
		local needClimb = ( wantClimbUp == true ) or ( goalDz > 160.0 )

		local navData = getNavData()
		local navCls = import( "NavigationSystemV1" )
		if not isValid( navData ) or navCls == nil or navCls.K2_ProjectPointToNavigation == nil then
			return goalUx, goalUy, false
		end

		local badSpots = bs._ff7fsAiBadSpots or {}
		local bestScore = -1e9
		local bestUx, bestUy = goalUx, goalUy
		local foundWalkable = false
		local baseAng = math.atan( goalUy, goalUx )
		-- Probe 8 directions relative to goal: straight, +-45, +-90, +-135, 180
		local offsets = { 0.0, 0.7854, -0.7854, 1.5708, -1.5708, 2.3562, -2.3562, 3.1416 }
		for _, off in ipairs( offsets ) do
			local ang = baseAng + off
			local ux, uy = math.cos( ang ), math.sin( ang )
			-- Close-range 1.35m wall-collision probe: rejects walls right in front of the capsule BEFORE bumping!
			local probe0 = FVector( myLoc.X + ux * 135.0, myLoc.Y + uy * 135.0, myLoc.Z + 45.0 )
			local hit0, p0 = projectNavPoint( world, navCls, navData, probe0, FVector( 85.0, 85.0, 240.0 ) )
			local closeClear = true
			if not hit0 or p0 == nil then
				closeClear = false
			else
				local err0 = math.sqrt( ( p0.X - probe0.X ) ^ 2 + ( p0.Y - probe0.Y ) ^ 2 )
				local dz0 = p0.Z - myLoc.Z
				if err0 > 95.0 or dz0 > 145.0 or dz0 < -240.0 then
					closeClear = false
				end
			end

			local probe1 = FVector( myLoc.X + ux * 270.0, myLoc.Y + uy * 270.0, myLoc.Z + 55.0 )
			local hit1, p1 = projectNavPoint( world, navCls, navData, probe1, FVector( 110.0, 110.0, 280.0 ) )
			if closeClear and hit1 and p1 ~= nil then
				local stepDz = p1.Z - myLoc.Z
				local projErr = math.sqrt( ( p1.X - probe1.X ) * ( p1.X - probe1.X ) + ( p1.Y - probe1.Y ) * ( p1.Y - probe1.Y ) )
				-- Reject walls (projected back onto player) and sheer cliffs (step > +165cm or drop < -260cm)
				if projErr < 165.0 and stepDz <= 165.0 and stepDz >= -260.0 then
					foundWalkable = true
					local align = ux * goalUx + uy * goalUy
					local score = align * 1.45
					-- Bonus for second-hop openness (avoids dead-end alcoves/corners)
					local probe2 = FVector( p1.X + ux * 300.0, p1.Y + uy * 300.0, p1.Z + 55.0 )
					local hit2, p2 = projectNavPoint( world, navCls, navData, probe2, FVector( 125.0, 125.0, 280.0 ) )
					if hit2 and p2 ~= nil then
						local dz2 = p2.Z - p1.Z
						if dz2 <= 175.0 and dz2 >= -270.0 then
							score = score + 0.95
							if needClimb and ( p2.Z - myLoc.Z ) > 20.0 then
								score = score + math.min( 2.8, ( p2.Z - myLoc.Z ) / 70.0 )
							end
						end
					end
					-- Strong climb bonus for ramps/stairs leading upward out of a basement/underpass
					if needClimb and stepDz > 12.0 then
						score = score + math.min( 2.4, stepDz / 55.0 )
					end
					-- Penalize walking back into recently stuck spots
					for _, sp in ipairs( badSpots ) do
						if clock < ( sp.untilT or 0 ) then
							local bdx = ( myLoc.X + ux * 240.0 ) - sp.x
							local bdy = ( myLoc.Y + uy * 240.0 ) - sp.y
							if ( bdx * bdx + bdy * bdy ) < ( 380.0 * 380.0 ) then
								score = score - 2.6
							end
						end
					end
					if score > bestScore then
						bestScore = score
						bestUx, bestUy = ux, uy
					end
				end
			end
		end
		return bestUx, bestUy, foundWalkable
	end

	local function aimAt( targetLoc, useVertPitch, targetVel )
		local tx, ty, tz = targetLoc.X, targetLoc.Y, ( targetLoc.Z or myLoc.Z )
		local dx, dy = tx - myLoc.X, ty - myLoc.Y
		local horiz = math.sqrt( dx * dx + dy * dy )
		if horiz < 1.0 then return end
		-- Slight predictive lead on moving targets at medium/long range (>14m)
		if useVertPitch and targetVel ~= nil and horiz > 1400.0 then
			local leadT = math.min( 0.22, horiz / 16000.0 )
			tx = tx + ( targetVel.X or 0.0 ) * leadT
			ty = ty + ( targetVel.Y or 0.0 ) * leadT
			dx, dy = tx - myLoc.X, ty - myLoc.Y
			horiz = math.max( 1.0, math.sqrt( dx * dx + dy * dy ) )
		end
		local desiredYaw = math.deg( math.atan( dy, dx ) )
		local curYaw = desiredYaw
		pcall( function()
			local ar = player:K2_GetActorRotation()
			if ar ~= nil and ar.Yaw ~= nil then curYaw = ar.Yaw end
		end )
		-- Fast snap in combat (24 rad/s) so tracking stays locked on strafing opponents; smooth when exploring
		local diff = ( ( desiredYaw - curYaw + 180.0 ) % 360.0 ) - 180.0
		local blend = math.min( 1.0, ( dt or 0.033 ) * ( useVertPitch and 24.0 or 9.0 ) )
		local yaw = curYaw + diff * blend

		local pitch = -4.0
		if useVertPitch then
			local dz = ( tz + 30.0 ) - ( myLoc.Z + 38.0 )
			pitch = math.max( -34.0, math.min( 34.0, math.deg( math.atan( dz, horiz ) ) ) )
		end
		local rot = FRotator( pitch, yaw, 0.0 )
		if isValid( pc ) and pc.SetControlRotation ~= nil then pcall( pc.SetControlRotation, pc, rot ) end
		pcall( player.K2_SetActorRotation, player, FRotator( 0.0, yaw, 0.0 ), false )
		pcall( function()
			-- Keep StPlayerCharacter_BP's internal ActorDirection/GoalActorYaw synced so RInterpTo never fights aimAt!
			player.ActorDirection = yaw
			player.GoalActorYaw = yaw
		end )
		if isValid( player.SpringArm ) and not bs._ff7fsVrSpecActive then
			pcall( player.SpringArm.K2_SetRelativeRotation, player.SpringArm, rot, false, FHitResult(), true )
		end
		if bs._ff7fsVrFpActive then
			bs._ff7fsVrPrevCtrlYaw = yaw
			bs._ff7fsVrPrevBodyYaw = yaw
		end
	end

	-- Scan visible external 3D geometry around Laya (12-ray LIDAR + exact wall height measurement + 2.5D local map!)
	local myYawLidar = 0.0
	pcall( function()
		local ar = player:K2_GetActorRotation()
		if ar ~= nil and ar.Yaw ~= nil then myYawLidar = ar.Yaw end
	end )
	local lidarScan = scanLidarMap( bs, player, myLoc, myYawLidar, clock )

	local lastMoveUx, lastMoveUy = nil, nil
	local lastRouteLen, lastRouteNextState, lastRouteNextH = 0, "clear", 0
	local function moveDir( dx, dy, scale, destLocForNav, wantClimbUp )
		if clock < ( bs._ff7fsAiEscapeUntil or 0 ) then
			local ex, ey = bs._ff7fsAiEscapeX or 1.0, bs._ff7fsAiEscapeY or 0.0
			lastMoveUx, lastMoveUy = ex, ey
			pcall( player.AddMovementInput, player, FVector( ex, ey, 0.0 ), 1.0, false )
			return ex, ey
		end
		local ux, uy = 0.0, 0.0
		if destLocForNav ~= nil then
			-- FACADE OPENING ROUTER: When an un-climbable tall wall sits between Laya and her destination,
			-- steer directly to the exact Door/Entrance, Window, or shortest Corner measured by the end-to-end LIDAR facade scan!
			local effectiveDest = destLocForNav
			if bs._ff7fsAiFacadeTarget ~= nil then
				local ft = bs._ff7fsAiFacadeTarget
				local dToPass = dist2D( myLoc, { X = ft.passX, Y = ft.passY } )
				if clock >= ( ft.untilT or 0 ) or dToPass < 1.85 then
					bs._ff7fsAiFacadeTarget = nil
				else
					-- Once aligned near the opening (<2.6m), push through to passX/passY (and hop if it's a window!)
					local dToEntry = dist2D( myLoc, { X = ft.x, Y = ft.y } )
					if dToEntry < 2.6 then
						effectiveDest = FVector( ft.passX, ft.passY, myLoc.Z )
						if ft.kind == "window" and lidarScan ~= nil then lidarScan.windowAhead = true end
					else
						effectiveDest = FVector( ft.x, ft.y, myLoc.Z )
					end
				end
			elseif bs._ff7fsAiFacadeOpenings ~= nil and clock < ( bs._ff7fsAiFacadeUntil or 0 )
				and bs._ff7fsAiFacadeWallIp ~= nil and bs._ff7fsAiFacadeWallN ~= nil
				and dist2D( myLoc, destLocForNav ) > 3.5 then
				-- Confirm destination is actually BEHIND the scanned wall plane (dot with outward normal < -0.8m)
				local wip, wn = bs._ff7fsAiFacadeWallIp, bs._ff7fsAiFacadeWallN
				local destSide = ( destLocForNav.X - wip.X ) * wn.x + ( destLocForNav.Y - wip.Y ) * wn.y
				local mySide = ( myLoc.X - wip.X ) * wn.x + ( myLoc.Y - wip.Y ) * wn.y
				if mySide > 30.0 and destSide < -80.0 then
					local bestOp, bestScore = nil, 1e9
					for _, op in ipairs( bs._ff7fsAiFacadeOpenings ) do
						local d1 = dist2D( myLoc, { X = op.x, Y = op.y } )
						local d2 = dist2D( { X = op.passX, Y = op.passY }, destLocForNav )
						-- Prefer Doors (-5.0m virtual bonus), then Windows (-2.8m bonus), then Structure Corners (0m)
						local bonus = ( op.kind == "door" ) and -5.0 or ( ( op.kind == "window" ) and -2.8 or 0.0 )
						local sc = d1 + d2 + bonus
						if sc < bestScore then
							bestScore = sc
							bestOp = op
						end
					end
					if bestOp ~= nil then
						bs._ff7fsAiFacadeTarget = {
							kind = bestOp.kind, x = bestOp.x, y = bestOp.y,
							passX = bestOp.passX, passY = bestOp.passY,
							untilT = clock + 4.5,
						}
						bs._ff7fsAiPath = nil
						bs._ff7fsAiPathReplanAt = 0
						effectiveDest = FVector( bestOp.x, bestOp.y, myLoc.Z )
					end
				end
			end

			-- Committed A* Waypoint Following: only replan when path finished, goal moved >6.5m,
			-- next waypoint became blocked by a tall_wall, urgent new wall <3.2m, or 2.2s elapsed!
			local path = bs._ff7fsAiPath
			local pIdx = bs._ff7fsAiPathIdx or 1
			local needReplan = ( path == nil or pIdx > #path )
			if not needReplan and bs._ff7fsAiPathDest ~= nil then
				if dist2D( effectiveDest, bs._ff7fsAiPathDest ) > 6.5 then
					needReplan = true
				end
			end
			if not needReplan and clock >= ( bs._ff7fsAiPathReplanAt or 0 ) then
				needReplan = true
			end
			if not needReplan and lidarScan ~= nil and lidarScan.fwDistM > 0 and lidarScan.fwDistM < 3.2 and lidarScan.fwState == "tall_wall" then
				needReplan = true
			end
			-- Advance committed waypoint cleanly when within 2.3m
			while not needReplan and path ~= nil and pIdx <= #path do
				local wp = path[ pIdx ]
				local wdx, wdy = wp.x - myLoc.X, wp.y - myLoc.Y
				if ( wdx * wdx + wdy * wdy ) < ( 230.0 * 230.0 ) then
					pIdx = pIdx + 1
					bs._ff7fsAiPathIdx = pIdx
				else
					-- Verify next waypoint didn't just become an impassable tall_wall/dead_end
					local cell = bs._ff7fsAiLocalMap and bs._ff7fsAiLocalMap[ lidarCellKey( wp.gx, wp.gy ) ] or nil
					if cell ~= nil and ( cell.state == "tall_wall" or cell.state == "dead_end" ) then
						needReplan = true
					end
					break
				end
			end
			if path == nil or pIdx > #path then needReplan = true end

			if needReplan then
				local rux, ruy, rLen, rSt, rH, wps = planLocalAStarRoute( bs, myLoc, effectiveDest, lidarScan )
				bs._ff7fsAiPath = wps
				bs._ff7fsAiPathIdx = 1
				bs._ff7fsAiPathDest = FVector( effectiveDest.X, effectiveDest.Y, effectiveDest.Z or myLoc.Z )
				bs._ff7fsAiPathReplanAt = clock + 2.2
				bs._ff7fsAiNavUx, bs._ff7fsAiNavUy = rux, ruy
				bs._ff7fsAiRouteLen = rLen
				bs._ff7fsAiRouteNextSt = rSt
				bs._ff7fsAiRouteNextH = rH
				ux, uy = rux, ruy
			else
				-- Follow committed waypoint smoothly (look slightly ahead to pIdx+1 if close for fluid turns!)
				local wp = path[ pIdx ]
				local lookWp = ( pIdx < #path ) and path[ pIdx + 1 ] or wp
				local dWp = math.sqrt( ( wp.x - myLoc.X ) ^ 2 + ( wp.y - myLoc.Y ) ^ 2 )
				local tgtWp = ( dWp < 300.0 ) and lookWp or wp
				local wdx, wdy = tgtWp.x - myLoc.X, tgtWp.y - myLoc.Y
				local wm = math.sqrt( wdx * wdx + wdy * wdy )
				if wm > 5.0 then
					ux, uy = wdx / wm, wdy / wm
				else
					ux, uy = bs._ff7fsAiNavUx or 1.0, bs._ff7fsAiNavUy or 0.0
				end
				bs._ff7fsAiNavUx, bs._ff7fsAiNavUy = ux, uy
				bs._ff7fsAiRouteLen = #path - pIdx + 1
				bs._ff7fsAiRouteNextSt = wp.state or "free"
				bs._ff7fsAiRouteNextH = wp.h or 0
			end
			lastRouteLen = bs._ff7fsAiRouteLen or 0
			lastRouteNextState = bs._ff7fsAiRouteNextSt or "clear"
			lastRouteNextH = bs._ff7fsAiRouteNextH or 0
		else
			local mag = math.sqrt( dx * dx + dy * dy )
			if mag < 1.0 then return 0.0, 0.0 end
			ux, uy = dx / mag, dy / mag
		end

		-- Smooth shoulder-feeler deflection around thin props / doorjambs (+-26 deg glide without stopping!)
		if destLocForNav ~= nil and lidarScan ~= nil and ( lidarScan.shoulderNudge or 0 ) ~= 0 then
			local nudgeRad = lidarScan.shoulderNudge * 0.45 -- ~26 deg
			local ca, sa = math.cos( nudgeRad ), math.sin( nudgeRad )
			ux, uy = ux * ca - uy * sa, ux * sa + uy * ca
		end

		-- Gentle steering smoothing during exploration so movement & camera never jitter left-right!
		if destLocForNav ~= nil and bs._ff7fsAiSmoothUx ~= nil then
			local sBlend = math.min( 1.0, ( dt or 0.033 ) * 9.5 )
			local sx = bs._ff7fsAiSmoothUx + ( ux - bs._ff7fsAiSmoothUx ) * sBlend
			local sy = bs._ff7fsAiSmoothUy + ( uy - bs._ff7fsAiSmoothUy ) * sBlend
			local sm = math.sqrt( sx * sx + sy * sy )
			if sm > 0.05 then ux, uy = sx / sm, sy / sm end
		end
		bs._ff7fsAiSmoothUx, bs._ff7fsAiSmoothUy = ux, uy

		lastMoveUx, lastMoveUy = ux, uy
		pcall( player.AddMovementInput, player, FVector( ux, uy, 0.0 ), scale or 1.0, false )
		return ux, uy
	end

	local function pickPatrolWaypoint()
		-- Occasionally climb a discovered nearby staircase/ramp for high ground & upper-floor loot!
		if type( bs._ff7fsAiKnownStairs ) == "table" and math.random() < 0.35 then
			local bestSt, bestStD = nil, 48.0
			for k, st in pairs( bs._ff7fsAiKnownStairs ) do
				if st ~= nil and ( clock - ( st.t or 0 ) ) < 45.0 then
					local sd = dist2D( myLoc, st )
					if sd >= 5.0 and sd < bestStD and isPointInsideSafe( st, zoneInfo ) then
						bestStD = sd
						bestSt = st
					end
				else
					bs._ff7fsAiKnownStairs[ k ] = nil
				end
			end
			if bestSt ~= nil then
				return FVector( bestSt.X, bestSt.Y, ( bestSt.Z or myLoc.Z ) + 260.0 )
			end
		end
		-- Pick an open-ground patrol target 25-55m away toward the safe zone interior so Laya never sits AFK
		local baseX, baseY = myLoc.X, myLoc.Y
		local dirX, dirY = math.cos( ( clock * 0.7 ) % 6.283 ), math.sin( ( clock * 0.7 ) % 6.283 )
		if zoneInfo.valid and zoneInfo.tgtCenter ~= nil then
			local zdx, zdy = zoneInfo.tgtCenter.X - myLoc.X, zoneInfo.tgtCenter.Y - myLoc.Y
			local zm = math.sqrt( zdx * zdx + zdy * zdy )
			if zm > 2000.0 then
				local ang = math.atan( zdy, zdx ) + ( math.random() - 0.5 ) * 1.4
				dirX, dirY = math.cos( ang ), math.sin( ang )
			else
				local ang = math.random() * 6.283
				dirX, dirY = math.cos( ang ), math.sin( ang )
			end
		end
		local distCm = 3000.0 + math.random() * 2500.0
		local cand = FVector( baseX + dirX * distCm, baseY + dirY * distCm, myLoc.Z + 120.0 )
		local navData = getNavData()
		local navCls = import( "NavigationSystemV1" )
		local hitP, pLoc = projectNavPoint( world, navCls, navData, cand, FVector( 450.0, 450.0, 700.0 ) )
		if hitP and pLoc ~= nil then
			return FVector( pLoc.X, pLoc.Y, pLoc.Z )
		end
		return cand
	end

	local function setAttack( wantFire, wantMelee, closeRange )
		local iam = InputActionManager.getInstance()
		if iam == nil or Define == nil or Define.InputActionType == nil then return end

		-- Track real bullet consumption so semi-auto/shotguns/snipers/post-swap guns NEVER stall on a held trigger!
		if bs._ff7fsAiLastAmmo == nil or ammo ~= bs._ff7fsAiLastAmmo then
			bs._ff7fsAiLastAmmo = ammo
			bs._ff7fsAiLastAmmoDropAt = clock
		end

		local fireNow = false
		if wantFire then
			if clock < ( bs._ff7fsAiTriggerCycleUntil or 0 ) then
				fireNow = false -- brief 80ms trigger release to cycle semi-auto/shotgun or re-arm after weapon swap!
			elseif bs._ff7fsAiFireHeld == true and ( clock - ( bs._ff7fsAiLastAmmoDropAt or clock ) ) >= 0.24 then
				-- Held trigger for 240ms without firing a bullet -> semi-auto/shotgun/post-swap stall -> cycle trigger NOW!
				bs._ff7fsAiTriggerCycleUntil = clock + 0.08
				bs._ff7fsAiLastAmmoDropAt = clock + 0.08
				fireNow = false
			elseif closeRange then
				fireNow = true -- full-auto keeps spraying continuously; semi-auto/shotgun cycles automatically every ~0.32s!
			else
				local period = ( tactic == "snipe" ) and 0.55 or 1.32
				local onLen = ( tactic == "snipe" ) and 0.30 or 1.20
				fireNow = ( ( clock % period ) < onLen )
			end
		else
			bs._ff7fsAiLastAmmoDropAt = clock
		end

		local meleeNow = wantMelee and ( ( clock % 0.24 ) < 0.13 )
		if fireNow ~= ( bs._ff7fsAiFireHeld == true ) and Define.InputActionType.ATTACK then
			bs._ff7fsAiFireHeld = fireNow
			if fireNow then bs._ff7fsAiLastAmmoDropAt = clock end
			pcall( iam.sendActionEventToBattlePlayer, iam, Define.InputActionType.ATTACK,
				fireNow and EInputEvent.IE_Pressed or EInputEvent.IE_Released )
		end
		if meleeNow ~= ( bs._ff7fsAiMeleeHeld == true ) and Define.InputActionType.MELEE_ATTACK then
			bs._ff7fsAiMeleeHeld = meleeNow
			pcall( iam.sendActionEventToBattlePlayer, iam, Define.InputActionType.MELEE_ATTACK,
				meleeNow and EInputEvent.IE_Pressed or EInputEvent.IE_Released )
		end
	end

	if clock >= ( bs._ff7fsAiStrafeFlip or 0 ) then
		bs._ff7fsAiStrafeFlip = clock + 1.5
		bs._ff7fsAiStrafeDir = -( bs._ff7fsAiStrafeDir or 1.0 )
	end
	local strafeDir = bs._ff7fsAiStrafeDir or 1.0

	local isMoving, wantFire, wantMelee, wantSprint, wantAim, wantCrouch, wantEvadeJump = false, false, false, false, false, false, false
	local liveEnemyLoc = ( enemyHasLos and isValid( enemyChar ) ) and enemyChar:K2_GetActorLocation() or nil
	local lastSeenAgeNow = ( bs._ff7fsAiLastSeenAt ~= nil ) and ( clock - bs._ff7fsAiLastSeenAt ) or 999.0
	local lastSeenValid = ( bs._ff7fsAiLastSeenPos ~= nil and lastSeenAgeNow < 14.0 )
	local lastSeenVertGap = lastSeenValid and math.abs( ( bs._ff7fsAiLastSeenPos.Z or myLoc.Z ) - myLoc.Z ) or 0.0
	-- If we have no LOS and lastSeenPos is on a different floor (>2.2m vertical gap) for >3.5s, climb out via NavMesh!
	local stuckBelowTarget = ( liveEnemyLoc == nil ) and lastSeenValid and ( lastSeenVertGap > 220.0 ) and ( lastSeenAgeNow > 3.5 )
	local combatLoc = liveEnemyLoc or ( ( lastSeenValid and not stuckBelowTarget ) and bs._ff7fsAiLastSeenPos or nil )
	local cDistM = ( liveEnemyLoc ~= nil ) and enemyDistM or ( ( combatLoc ~= nil ) and dist2D( myLoc, combatLoc ) or 999.0 )
	local activeMoveDest = nil

	-- Cap ambush crouch duration (max 5.5s, and NEVER camp in ambush if low HP without potions or no recent threat!)
	if tactic == "ambush" or tactic == "hold" then
		if bs._ff7fsAiAmbushStart == nil then bs._ff7fsAiAmbushStart = clock end
		local ambushElapsed = clock - bs._ff7fsAiAmbushStart
		local shouldBreakAmbush = ( liveEnemyLoc == nil )
			and ( ambushElapsed > 5.5 or lastSeenAgeNow > 12.0 or stuckBelowTarget or needHealLoot )
		if shouldBreakAmbush then
			tactic = ( bestPoi ~= nil ) and "loot" or "patrol"
		end
	else
		bs._ff7fsAiAmbushStart = nil
	end

	-- Check if the enemy is actually holding/firing a firearm (only evade-jump vs firearms, never bunny-hop vs melee!)
	local enemyHasGun = false
	if isValid( enemyChar ) then
		pcall( function()
			if enemyChar.IsGunStateFiring ~= nil and enemyChar:IsGunStateFiring() == true then
				enemyHasGun = true
			elseif enemyChar.GetEquipmentType ~= nil then
				local eq = enemyChar:GetEquipmentType()
				if eq == 1 or eq == 2 or ( EEquipmentType ~= nil and ( eq == EEquipmentType.PrimaryWeapon or eq == EEquipmentType.SecondaryWeapon ) ) then
					enemyHasGun = true
				end
			end
		end )
	end

	-- Read target velocity for smooth predictive aim lead at medium/long range
	local enemyVel = nil
	if liveEnemyLoc ~= nil and isValid( enemyChar ) then
		pcall( function() enemyVel = enemyChar:GetVelocity() end )
	end

	-- Immediate combat & priority overrides:
	-- 1) Never retreat when NO enemy is visible (los=false) and there is a chest/supply drop to loot!
	-- 2) Supply Drop within 240m inside safe zone = TOP PRIORITY whenever not in immediate close-range combat!
	local loadedGunReady = hasGun and ( ammo > 0 or reserveAmmo > 0 )
	local meleeCutoffM = ( loadedGunReady and ammo > 0 ) and 1.6 or 5.2
	local supplyDropActive = ( bestPoi ~= nil and bestPoi.poiType == "supply_drop" and poiDistM <= 380.0 and not outsideSafe )
	if liveEnemyLoc ~= nil and ( not hasGun ) and enemyHasGun and ( not enemyIsMonster ) and cDistM > 14.0 and ( underFire or cDistM < 32.0 ) then
		tactic = "retreat"
	elseif liveEnemyLoc ~= nil and ( not hasGun ) and ( not underFire ) and cDistM >= 32.0 and bestPoi ~= nil and not outsideSafe then
		tactic = "loot"
	elseif liveEnemyLoc ~= nil and ( underFire or cDistM < 26.0 or enemyIsMonster ) then
		-- Final 1v1 Showdown: when only 1 opponent remains (alive<=2) and we have a gun, NEVER retreat without heals — fight to win!
		local finalDuel = ( ( bs._ff7fsTeleAlive or 99 ) <= 2 ) and hasGun and ( not hasPotion )
		-- Fight back aggressively against any nearby rival or monster (only retreat if critical HP without potions vs non-monster gunner)
		if ( not finalDuel ) and myHp < 22.0 and not hasPotion and not enemyIsMonster and enemyHasGun then
			tactic = "retreat"
		elseif myHp < 48.0 and hasPotion and not enemyIsMonster and cDistM > 7.5 then
			tactic = "take_cover"
		elseif finalDuel or tactic == "loot" or tactic == "patrol" or tactic == "ambush" or tactic == "hold" then
			tactic = "attack"
		end
	elseif supplyDropActive and not ( outsideSafe and zoneInfo.shrinking ) and ( liveEnemyLoc == nil or ( cDistM > 26.0 and not underFire ) ) then
		-- Supply Drop nearby -> #1 TOP PRIORITY!
		tactic = "loot"
	elseif liveEnemyLoc == nil and ( tactic == "retreat" or tactic == "take_cover" ) and bestPoi ~= nil and not outsideSafe then
		-- Out of combat with low HP -> NEVER flee blindly past a chest that could contain Potions!
		tactic = "loot"
	elseif liveEnemyLoc == nil and needGearLoot and bestPoi ~= nil and not outsideSafe then
		tactic = "loot"
	end

	-- [FF7FS local preservation] Buster Sword priority on foot (see pickLayaBusterSwordTarget). Survival first: a
	-- close or shooting enemy, or a shrinking zone outside, still wins; the marker stays meanwhile.
	if forcePlayerBot and isBattle then
		local st = bs._ff7fsLayaSwordTarget
		if st ~= nil and ( not isValid( st.actor ) or st.actor.bHidden == true ) then
			pcall( ff7fsLog, "[LayaBusterSword] " .. st.kind .. " genuine sword gone before arrival (used or removed)" )
			bs._ff7fsLayaSwordTarget, bs._ff7fsLayaSwordDone = nil, true
		end
		st = pickLayaBusterSwordTarget( myLoc, false )
		if st ~= nil then
			local sd = dist2D( myLoc, st.loc )
			local sdz = math.abs( st.loc.Z - myLoc.Z ) / 100.0
			if sd <= 2.5 and sdz <= 3.0 then
				pcall( ff7fsLog, string.format( "[LayaBusterSword] ARRIVED at the %s genuine sword (%.1fm, dZ %.1fm): the player decides; Laya is free again",
					st.kind, sd, sdz ) )
				bs._ff7fsLayaSwordTarget, bs._ff7fsLayaSwordDone = nil, true
				bs._ff7fsAiPath = nil
			else
				local threat = liveEnemyLoc ~= nil and ( underFire or cDistM < 26.0 )
				if not threat and not ( outsideSafe and zoneInfo.shrinking ) then
					tactic = "buster_sword"
				end
			end
		end
	end

	-- Pause movement briefly while:
	--   a) Opening a TreasureBox / SupplyBox (full 3.4s cast + pop-out!)
	--   b) Drinking a healing Potion
	--   c) Standing inside our own self-cast Cure Materia healing ring!
	--   d) Vacuuming freshly popped chest/supply-drop items right around our feet!
	local healingHoldNow = ( clock < ( bs._ff7fsAiHealingUntil or 0 ) ) and ( liveEnemyLoc == nil or cDistM > 5.0 )
	local cureStandNow = ( clock < ( bs._ff7fsAiCureStandUntil or 0 ) ) and ( myHp < 96.0 ) and ( liveEnemyLoc == nil or cDistM > 6.0 ) and ( not underFire )
	local openingBoxNow = ( clock < ( bs._ff7fsAiOpeningBoxUntil or 0 ) ) and ( liveEnemyLoc == nil or cDistM > 10.0 ) and ( not underFire )
	local vacuumingBoxNow = ( not openingBoxNow ) and ( clock < ( bs._ff7fsAiRecentBoxVacuumUntil or 0 ) )
		and ( bs._ff7fsAiRecentBoxPos ~= nil ) and ( dist2D( myLoc, bs._ff7fsAiRecentBoxPos ) <= 6.5 )
		and ( liveEnemyLoc == nil or cDistM > 12.0 ) and ( not underFire )

	if openingBoxNow or healingHoldNow or cureStandNow then
		isMoving = false
		wantSprint = false
		wantFire = false
		wantMelee = false
		wantAim = false
	end

	-- Rapid unpredictable zig-zag strafe flip when under fire so she never gets beamed in a straight line!
	if underFire and clock >= ( bs._ff7fsAiUnderFireFlip or 0 ) then
		bs._ff7fsAiUnderFireFlip = clock + 0.70
		bs._ff7fsAiStrafeDir = -( bs._ff7fsAiStrafeDir or 1.0 )
		strafeDir = bs._ff7fsAiStrafeDir
	end

	-- Check if any freshly popped ground item is sitting 1.2m..4.5m from a box we JUST opened!
	local vacuumStepLoc = nil
	if vacuumingBoxNow then
		pcall( function()
			local scene = bs._scene
			local pickupDS = scene and scene._battlePickupItemDataStore or nil
			local hasImmediate = ( pickupDS ~= nil and type( pickupDS._sortedPickupItemList ) == "table" and #pickupDS._sortedPickupItemList > 0 )
			if not hasImmediate then
				local uiState = UEDataStore.getBattleUIState()
				local pList = isValid( uiState ) and uiState.PickupItems or nil
				if pList ~= nil then
					local bestD = 4.6
					local function chkItem( a )
						if not isValid( a ) then return end
						local loc = nil
						pcall( function() loc = a:K2_GetActorLocation() end )
						if loc ~= nil and dist2D( bs._ff7fsAiRecentBoxPos, loc ) <= 4.5 then
							local dm = dist2D( myLoc, loc )
							if dm >= 0.8 and dm < bestD then
								bestD = dm
								vacuumStepLoc = FVector( loc.X, loc.Y, loc.Z or myLoc.Z )
							end
						end
					end
					if pList.Num ~= nil and pList.Get ~= nil then
						for i = 0, pList:Num() - 1 do pcall( chkItem, pList:Get( i ) ) end
					elseif type( pList ) == "table" then
						for _, a in pairs( pList ) do pcall( chkItem, a ) end
					end
				end
			end
		end )
	end

	if openingBoxNow or healingHoldNow or cureStandNow then
		-- Hold steady while chest opening, potion drinking, or Cure ring ticks finish cleanly!
		if ( healingHoldNow or cureStandNow ) and liveEnemyLoc ~= nil then
			aimAt( liveEnemyLoc, true, enemyVel )
		end
	elseif vacuumingBoxNow then
		-- Post-box loot vacuum: step directly onto freshly popped items & stay until ALL valuable items are picked up!
		if vacuumStepLoc ~= nil then
			activeMoveDest = vacuumStepLoc
			local ux, uy = moveDir( vacuumStepLoc.X - myLoc.X, vacuumStepLoc.Y - myLoc.Y, 0.85, nil, false )
			aimAt( vacuumStepLoc, false )
			isMoving = true
			wantSprint = false
		else
			isMoving = false
			wantSprint = false
			if bs._ff7fsAiRecentBoxPos ~= nil then aimAt( bs._ff7fsAiRecentBoxPos, false ) end
		end
	elseif tactic == "buster_sword" and bs._ff7fsLayaSwordTarget ~= nil then
		-- [FF7FS local preservation] walk / sprint to the genuine Buster Sword (keeps the marker until arrival)
		local sl = bs._ff7fsLayaSwordTarget.loc
		activeMoveDest = sl
		local ux, uy = moveDir( sl.X - myLoc.X, sl.Y - myLoc.Y, 1.0, sl, ( sl.Z - myLoc.Z ) > 120.0 )
		aimAt( FVector( myLoc.X + ux * 400.0, myLoc.Y + uy * 400.0, myLoc.Z ), false )
		isMoving = true
		wantSprint = dist2D( myLoc, sl ) > 6.0
	elseif tactic == "rotate_zone" and zoneInfo.valid then
		local safeDest = pickSafeDestination( myLoc, zoneInfo )
		activeMoveDest = safeDest
		local ux, uy = moveDir( safeDest.X - myLoc.X, safeDest.Y - myLoc.Y, 1.0, safeDest, true )
		isMoving = true
		wantSprint = true
		if liveEnemyLoc ~= nil and cDistM < 28.0 then
			aimAt( liveEnemyLoc, true, enemyVel )
			wantFire = hasGun
			wantAim = hasGun
		else
			aimAt( FVector( myLoc.X + ux * 400.0, myLoc.Y + uy * 400.0, myLoc.Z ), false )
		end
	elseif tactic == "loot" and bestPoi ~= nil then
		local pd = dist2D( myLoc, bestPoi.loc )
		if pd > 1.35 then
			activeMoveDest = bestPoi.loc
			local poiClimb = ( bestPoi.hasZ ~= false ) and ( ( ( bestPoi.loc.Z or myLoc.Z ) - myLoc.Z ) > 120.0 )
			local ux, uy = moveDir( bestPoi.loc.X - myLoc.X, bestPoi.loc.Y - myLoc.Y, 1.0, bestPoi.loc, poiClimb )
			aimAt( FVector( myLoc.X + ux * 400.0, myLoc.Y + uy * 400.0, myLoc.Z ), false )
			isMoving = true
			wantSprint = ( pd > 6.5 )
		else
			-- Arrived right inside the chest/item overlap trigger: hold cleanly until OPEN_BOX + vacuum finish!
			aimAt( bestPoi.loc, false )
			wantMelee = ( bestPoi.poiType == "chest" )
			if openingBoxNow or vacuumingBoxNow then
				bs._ff7fsAiPoiArriveAt = clock
			elseif bs._ff7fsAiPoiArriveAt == nil then
				bs._ff7fsAiPoiArriveAt = clock
			elseif clock >= ( bs._ff7fsAiPoiArriveAt + 2.4 ) then
				bs._ff7fsAiVisitedPois[ bestPoi.uid ] = clock + 120.0
				bs._ff7fsAiPoiArriveAt = nil
			end
		end
		if liveEnemyLoc ~= nil and cDistM < 28.0 then
			aimAt( liveEnemyLoc, true, enemyVel )
			wantMelee = ( cDistM < meleeCutoffM ) or ( not hasGun and cDistM < 6.0 )
			wantFire = ( not wantMelee ) and hasGun
		end
	elseif tactic == "ambush" or tactic == "hold" then
		wantCrouch = ( liveEnemyLoc == nil )
		if liveEnemyLoc ~= nil then
			aimAt( liveEnemyLoc, true, enemyVel )
			wantMelee = ( cDistM < meleeCutoffM )
			wantFire = ( not wantMelee ) and hasGun and ( cDistM < 50.0 )
			wantAim = wantFire
		elseif combatLoc ~= nil then
			aimAt( combatLoc, false )
		elseif bestPoi ~= nil then
			aimAt( bestPoi.loc, false )
		end
	elseif tactic == "snipe" and liveEnemyLoc ~= nil then
		wantCrouch = ( cDistM > 22.0 )
		aimAt( liveEnemyLoc, true, enemyVel )
		wantAim = hasGun
		wantFire = hasGun and ( cDistM < 88.0 )
	elseif tactic == "take_cover" then
		if liveEnemyLoc ~= nil then
			local dx, dy = liveEnemyLoc.X - myLoc.X, liveEnemyLoc.Y - myLoc.Y
			local mag = math.max( 1.0, math.sqrt( dx * dx + dy * dy ) )
			local ux, uy = dx / mag, dy / mag
			moveDir( ( -uy * strafeDir ) * 0.90 - ux * 0.45, ( ux * strafeDir ) * 0.90 - uy * 0.45, 1.0, nil, false )
			-- Face threat and fire suppressing shots if armed while sliding sideways into cover (never show back!)
			aimAt( liveEnemyLoc, true, enemyVel )
			if hasGun and ammo > 0 and cDistM < 45.0 then
				wantFire = true
				wantAim = false
			end
			isMoving = true
			wantSprint = ( not wantFire )
			wantEvadeJump = enemyHasGun and underFire
		else
			wantCrouch = true
		end
	elseif tactic == "retreat" and combatLoc ~= nil then
		local rx, ry = myLoc.X - combatLoc.X, myLoc.Y - combatLoc.Y
		local mag = math.max( 1.0, math.sqrt( rx * rx + ry * ry ) )
		local rux, ruy = rx / mag, ry / mag
		-- Strong lateral zig-zag retreat (never run straight away exposing the back!)
		local escapeGoal = FVector( myLoc.X + ( rux * 0.65 - ruy * strafeDir * 0.85 ) * 1200.0, myLoc.Y + ( ruy * 0.65 + rux * strafeDir * 0.85 ) * 1200.0, myLoc.Z + 120.0 )
		activeMoveDest = escapeGoal
		local ux, uy = moveDir( escapeGoal.X - myLoc.X, escapeGoal.Y - myLoc.Y, 1.0, escapeGoal, true )
		isMoving = true
		wantEvadeJump = enemyHasGun and underFire
		if liveEnemyLoc ~= nil and ( ( hasGun and ammo > 0 and cDistM < 48.0 ) or cDistM < 6.0 ) then
			-- Return suppressing fire over the shoulder while zig-zagging out so she never eats free shots in the back!
			aimAt( liveEnemyLoc, true, enemyVel )
			wantMelee = ( cDistM < meleeCutoffM )
			wantFire = ( not wantMelee ) and hasGun and ( ammo > 0 )
			wantAim = false
			wantSprint = false
		else
			aimAt( FVector( myLoc.X + ux * 400.0, myLoc.Y + uy * 400.0, myLoc.Z ), false )
			wantSprint = true
		end
	elseif ( tactic == "follow" or tactic == "heal_ally" ) and allyChar ~= nil then
		local al = allyChar:K2_GetActorLocation()
		local stopDist = ( tactic == "heal_ally" ) and 2.8 or 4.5
		if allyDistM > stopDist then
			activeMoveDest = al
			local ux, uy = moveDir( al.X - myLoc.X, al.Y - myLoc.Y, 1.0, al, ( al.Z - myLoc.Z ) > 120.0 )
			isMoving = true
			wantSprint = ( allyDistM > 14.0 )
			if liveEnemyLoc == nil then
				aimAt( FVector( myLoc.X + ux * 400.0, myLoc.Y + uy * 400.0, myLoc.Z ), false )
			end
		end
		if liveEnemyLoc ~= nil and cDistM < 30.0 then
			aimAt( liveEnemyLoc, true, enemyVel )
			wantMelee = ( cDistM < meleeCutoffM )
			wantFire = ( not wantMelee ) and hasGun
		elseif not isMoving then
			aimAt( al, false )
		end
	elseif combatLoc ~= nil then
		local dx, dy = combatLoc.X - myLoc.X, combatLoc.Y - myLoc.Y
		if tactic == "flank" and liveEnemyLoc ~= nil then
			aimAt( liveEnemyLoc, true, enemyVel )
			local px, py = -dy * strafeDir, dx * strafeDir
			-- Confident forward push while flanking (advance decisively instead of passively circling far away!)
			local fwdBias = ( cDistM > 12.0 ) and 0.85 or ( ( cDistM > 5.5 ) and 0.45 or 0.15 )
			moveDir( px * 0.70 + dx * fwdBias, py * 0.70 + dy * fwdBias, 1.0, nil, false )
			isMoving = true
			wantMelee = ( cDistM < meleeCutoffM )
			wantFire = ( not wantMelee ) and hasGun and ( cDistM < 50.0 )
			wantSprint = ( cDistM > 18.0 and not wantFire )
			wantEvadeJump = enemyHasGun and underFire
			wantAim = wantFire and ( cDistM > 14.0 )
		elseif tactic == "hunt" then
			if cDistM > 3.0 then
				activeMoveDest = combatLoc
				local ux, uy = moveDir( dx, dy, 1.0, combatLoc, ( ( combatLoc.Z or myLoc.Z ) - myLoc.Z ) > 120.0 )
				isMoving = true
				wantSprint = ( cDistM > 10.0 )
				if liveEnemyLoc ~= nil then
					aimAt( liveEnemyLoc, true, enemyVel )
				else
					aimAt( FVector( myLoc.X + ux * 400.0, myLoc.Y + uy * 400.0, myLoc.Z ), false )
				end
			else
				aimAt( combatLoc, liveEnemyLoc ~= nil, enemyVel )
			end
			if liveEnemyLoc ~= nil then
				wantMelee = ( cDistM < meleeCutoffM )
				wantFire = ( not wantMelee ) and hasGun and ( cDistM < 50.0 )
				wantAim = wantFire and ( cDistM > 12.0 )
			end
		else
			-- Direct aggressive attack: keep ideal 9-12m kiting distance vs Melee rushers when we hold a loaded gun,
			-- close to ~7.5m vs gunners, or charge straight into <2.4m melee if unarmed!
			aimAt( combatLoc, liveEnemyLoc ~= nil, enemyVel )
			local kiteMelee = loadedGunReady and ammo > 0 and ( not enemyHasGun ) and ( liveEnemyLoc ~= nil )
			local idealDist = kiteMelee and 10.5 or ( hasGun and 7.5 or 2.4 )
			if kiteMelee and cDistM < 8.5 then
				-- Backpedal + lateral strafe away from sword rusher while blasting them with our gun!
				moveDir( -dx * 0.78 + ( -dy * strafeDir ) * 0.65, -dy * 0.78 + ( dx * strafeDir ) * 0.65, 1.0, nil, false )
				isMoving = true
				wantSprint = false
			elseif cDistM > idealDist then
				activeMoveDest = combatLoc
				moveDir( dx * 0.88 + ( -dy * strafeDir ) * 0.35, dy * 0.88 + ( dx * strafeDir ) * 0.35, 1.0, combatLoc, ( ( combatLoc.Z or myLoc.Z ) - myLoc.Z ) > 120.0 )
				isMoving = true
				wantSprint = ( not hasGun and cDistM > 5.0 ) or ( cDistM > 18.0 )
			else
				moveDir( -dy * strafeDir * 0.75 + dx * 0.30, dx * strafeDir * 0.75 + dy * 0.30, 0.95, nil, false )
				isMoving = true
			end
			wantEvadeJump = enemyHasGun and underFire and ( cDistM > 7.0 )
			if liveEnemyLoc ~= nil then
				wantMelee = ( cDistM < meleeCutoffM ) or ( not hasGun and cDistM < 6.0 )
				wantFire = ( not wantMelee ) and hasGun and ( cDistM < 50.0 )
				wantAim = wantFire and ( cDistM > 14.0 )
			end
		end
	elseif zoneInfo.valid and outsideSafe then
		local safeDest = pickSafeDestination( myLoc, zoneInfo )
		activeMoveDest = safeDest
		local ux, uy = moveDir( safeDest.X - myLoc.X, safeDest.Y - myLoc.Y, 1.0, safeDest, true )
		aimAt( FVector( myLoc.X + ux * 400.0, myLoc.Y + uy * 400.0, myLoc.Z ), false )
		isMoving = true
		wantSprint = true
	elseif allyChar ~= nil and allyDistM > 4.5 then
		local al = allyChar:K2_GetActorLocation()
		activeMoveDest = al
		local ux, uy = moveDir( al.X - myLoc.X, al.Y - myLoc.Y, 1.0, al, ( al.Z - myLoc.Z ) > 120.0 )
		aimAt( FVector( myLoc.X + ux * 400.0, myLoc.Y + uy * 400.0, myLoc.Z ), false )
		isMoving = true
	else
		-- Active Battle Royale patrol / basement climb-out so Laya ALWAYS explores, loots, and climbs stairs out of dead ends!
		local pat = bs._ff7fsAiPatrolTarget
		if pat == nil or dist2D( myLoc, pat ) < 4.5 or clock >= ( bs._ff7fsAiPatrolExpire or 0 ) then
			pat = pickPatrolWaypoint()
			bs._ff7fsAiPatrolTarget = pat
			bs._ff7fsAiPatrolExpire = clock + 16.0
		end
		activeMoveDest = pat
		local ux, uy = moveDir( pat.X - myLoc.X, pat.Y - myLoc.Y, 1.0, pat, stuckBelowTarget or ( ( bs._ff7fsAiStuckStreak or 0 ) > 0 ) )
		aimAt( FVector( myLoc.X + ux * 400.0, myLoc.Y + uy * 400.0, myLoc.Z ), false )
		isMoving = true
		wantSprint = true
	end

	local function runSmartLooter( allowBoxOpen )
		local lootInterval = vacuumingBoxNow and 0.12 or 0.18
		if clock < ( bs._ff7fsAiLootNext or 0 ) then return end
		bs._ff7fsAiLootNext = clock + lootInterval
		local scene = bs._scene
		if scene == nil then return end
		local pickupDS = scene._battlePickupItemDataStore
		local invDS = scene._battleInventoryDataStore
		local pDS = bs._battlePlayerDataStore
		local iam = InputActionManager and InputActionManager.getInstance and InputActionManager.getInstance() or nil
		if pickupDS == nil or invDS == nil or pDS == nil or iam == nil then return end

		-- 0) Auto-open closed building doors so Laya walks seamlessly into loot rooms!
		if pDS._doorList ~= nil then
			pcall( function()
				for _, door in pairs( pDS._doorList ) do
					if door ~= nil and not door.isOpen and door.rawData ~= nil and isValid( door.rawData ) then
						local dUid = "door_" .. tostring( door.rawData )
						if clock >= ( bs._ff7fsAiOpenedDoors and bs._ff7fsAiOpenedDoors[ dUid ] or 0 ) then
							bs._ff7fsAiOpenedDoors = bs._ff7fsAiOpenedDoors or {}
							bs._ff7fsAiOpenedDoors[ dUid ] = clock + 3.0
							BattleUIStateUtility.setTargetDoor( door.rawData )
							iam:sendActionEvent( Define.InputActionType.OPEN_DOOR, EInputEvent.IE_Pressed )
							break
						end
					end
				end
			end )
		end

		-- 1) Open nearby Treasure Boxes / Supply Boxes / AirDrop ReliefBoxes automatically (hold full 3.4s + vacuum!)
		if allowBoxOpen and pDS._ornamentList ~= nil then
			local openedOrn = false
			pcall( function()
				for _, orn in pairs( pDS._ornamentList ) do
					if orn ~= nil and orn.rawData ~= nil and isValid( orn.rawData ) then
						local ot = orn.ornamentType
						local skip = ( EStOrnamentType ~= nil ) and (
							ot == EStOrnamentType.ExchangeBox or ot == EStOrnamentType.VendingBox
							or ot == EStOrnamentType.Barter or ot == EStOrnamentType.RespawnOrnament
							or ot == EStOrnamentType.DeathBox or ot == EStOrnamentType.None
							or ot == EStOrnamentType.Imitation or ot == EStOrnamentType.Bench
							or ot == EStOrnamentType.JukeBox )
						if not skip then
							local uid = "orn_" .. tostring( orn.rawData )
							if clock >= ( bs._ff7fsAiOpenedOrns and bs._ff7fsAiOpenedOrns[ uid ] or 0 ) then
								local isBigDrop = ( EStOrnamentType ~= nil and ( ot == EStOrnamentType.ReliefBox or ot == EStOrnamentType.VariantSpecialReliefBox ) )
								bs._ff7fsAiOpenedOrns = bs._ff7fsAiOpenedOrns or {}
								bs._ff7fsAiOpenedOrns[ uid ] = clock + 12.0
								bs._ff7fsAiOpeningBoxUntil = clock + ( isBigDrop and 4.2 or 3.4 )
								bs._ff7fsAiRecentBoxPos = FVector( myLoc.X, myLoc.Y, myLoc.Z )
								bs._ff7fsAiRecentBoxVacuumUntil = clock + ( isBigDrop and 10.0 or 7.6 )
								bs._ff7fsAiRecentBoxEmptyCount = 0
								if bs._ff7fsAiSprintHeld then
									bs._ff7fsAiSprintHeld = false
									pcall( function() if player.RpcS_SetSprint ~= nil then player:RpcS_SetSprint( false ) end end )
								end
								BattleUIStateUtility.setTargetOrnament( orn.rawData )
								iam:sendActionEvent( Define.InputActionType.ORNAMENT_ACTION, EInputEvent.IE_Pressed )
								pcall( ff7fsLog, "[LayaLoot] OPEN_BOX type=" .. tostring( ot ) )
								emitTeleEvent( bs, "OPEN_BOX", "type=" .. tostring( ot ), { orn_type = tostring( ot ) } )
								openedOrn = true
								break
							end
						end
					end
				end
			end )
			if openedOrn then return end
		end

		-- 2) Open nearby dead enemy Death Box automatically so Laya can inspect and take upgrades!
		if allowBoxOpen and pDS._deathBoxList ~= nil and pickupDS._deathBox == nil then
			local db = pDS._deathBoxList[ 1 ]
			if db ~= nil and isValid( db ) then
				local dbKey = "db_" .. tostring( db )
				if clock >= ( bs._ff7fsAiOpenedDeathBoxes and bs._ff7fsAiOpenedDeathBoxes[ dbKey ] or 0 ) then
					bs._ff7fsAiOpenedDeathBoxes = bs._ff7fsAiOpenedDeathBoxes or {}
					bs._ff7fsAiOpenedDeathBoxes[ dbKey ] = clock + 25.0
					bs._ff7fsAiDeathBoxOpenAt = clock
					pcall( function()
						pickupDS:setDeathBox( db )
						if player.OpenSelectablePickupItem ~= nil then
							player:OpenSelectablePickupItem( db )
						end
						pcall( ff7fsLog, "[LayaLoot] OPEN_DEATHBOX" )
						emitTeleEvent( bs, "OPEN_DEATHBOX", "opened enemy deathbox", {} )
					end )
					return
				end
			end
		end

		-- Helper: evaluate & pick up ONLY valuable items or strict higher-rarity upgrades (never junk!)
		local function getNumRarity( item )
			if item == nil then return 0 end
			local r = tonumber( item.rarity )
			if r ~= nil and r > 0 then return r end
			if item.rawData ~= nil and BattleInventoryUtility and BattleInventoryUtility.getItemRarity then
				local okR, val = pcall( BattleInventoryUtility.getItemRarity, item.rawData )
				if okR and tonumber( val ) ~= nil then return tonumber( val ) end
			end
			if item.itemId ~= nil and BattleInventoryUtility and BattleInventoryUtility.getItemRarityByItemId then
				local okR, val = pcall( BattleInventoryUtility.getItemRarityByItemId, item.itemId )
				if okR and tonumber( val ) ~= nil then return tonumber( val ) end
			end
			return 1
		end

		local function trySmartPickFromList( itemList, fromDeathBox )
			if type( itemList ) ~= "table" or #itemList == 0 then return false end
			if pickupDS._canPickUpItem == false then return false end

			local priGun, secGun = invDS._primaryGunData, invDS._secondaryGunData
			local priHas = ( priGun ~= nil and priGun.rawData ~= nil )
			local secHas = ( secGun ~= nil and secGun.rawData ~= nil )
			local bothFull = priHas and secHas
			local priAmmo = priHas and priGun.ammoId or nil
			local secAmmo = secHas and secGun.ammoId or nil
			bs._ff7fsAiRecentWeaponPicks = bs._ff7fsAiRecentWeaponPicks or {}

			local bestChoice = nil
			local bestScore = 0
			for _, it in ipairs( itemList ) do
				if it ~= nil and it.rawData ~= nil and it.itemId ~= nil then
					local itType = it.itemType
					local candR = getNumRarity( it )
					local isWeapon = ( EItemType ~= nil and itType == EItemType.Weapon )
					-- Prevent ping-pong swapping weapons we just picked/dropped within 12s!
					local skipRecent = isWeapon and clock < ( bs._ff7fsAiRecentWeaponPicks[ tostring( it.itemId ) ] or 0 )
					local okEst, est = false, nil
					if not skipRecent then
						okEst, est = pcall( BattleInventoryUtility.estimatePickupItem, it.rawData )
					end
					if okEst and est ~= nil then
						local status = est.PickupStatus
						local amount = 1
						pcall( function()
							amount = BattleInventoryUtility.getEnablePickupAmount( it.itemId, itType, it.extraAmount or it.amount or 1, pickupDS, invDS ) or 1
						end )

						-- CRITICAL FIX: When BOTH gun slots are occupied, treat Weapons as Exchange ONLY (never Enable),
						-- so Laya NEVER ping-pong swaps equal/lower rarity guns on the floor!
						local forceExchange = isWeapon and bothFull

						-- Direct pickup into free/stackable slot (Enable)
						if status == EStPickupStatusType.Enable and amount > 0 and not forceExchange then
							local sc = 0
							if isWeapon then
								sc = 90 + candR * 20
							elseif EItemType ~= nil and itType == EItemType.Accessory then
								sc = 75 + candR * 18
							elseif EItemType ~= nil and itType == EItemType.Materia then
								-- Prioritize Cure Materia (51100006) above almost everything so Laya can self-heal endlessly!
								sc = ( it.itemId == 51100006 ) and 118 or ( 70 + candR * 18 )
							elseif EItemType ~= nil and itType == EItemType.ConsumeItem then
								-- Strongly prioritize Mega/Hi-Potions (61301000/61201000) & Potions (61101000)
								if it.itemId == 61201000 or it.itemId == 61301000 then
									sc = 115
								elseif it.itemId == 61101000 then
									sc = 96
								else
									sc = 45 + candR * 8
								end
							elseif EItemType ~= nil and itType == EItemType.Ammo then
								-- ONLY take ammo that fits our equipped Primary or Secondary weapon!
								if ( priAmmo ~= nil and it.itemId == priAmmo ) or ( secAmmo ~= nil and it.itemId == secAmmo ) then
									sc = 68
								end
							else
								-- Scopes/attachments/specials that fit our gear directly
								sc = 40 + candR * 10
							end
							if sc > bestScore then
								bestScore = sc
								bestChoice = { item = it, amount = amount, swapRaw = nil, rarity = candR, oldRarity = 0, isWeapon = isWeapon }
							end

						-- Smart Upgrade / Exchange: ONLY swap if strictly higher rarity than our weakest equipped item!
						elseif status == EStPickupStatusType.Exchange or forceExchange then
							local swapRaw, oldR = nil, 999
							if isWeapon then
								if priHas then
									local pr = getNumRarity( priGun )
									if pr < oldR then oldR = pr; swapRaw = priGun.rawData end
								end
								if secHas then
									local sr = getNumRarity( secGun )
									if sr < oldR then oldR = sr; swapRaw = secGun.rawData end
								end
							elseif EItemType ~= nil and itType == EItemType.Accessory and type( invDS._accessories ) == "table" then
								local dup = false
								for _, acc in pairs( invDS._accessories ) do
									if acc ~= nil and acc.itemId == it.itemId then dup = true; break end
									if acc ~= nil and acc.rawData ~= nil and not acc.isLockDiscard then
										local ar = getNumRarity( acc )
										if ar < oldR then oldR = ar; swapRaw = acc.rawData end
									end
								end
								if dup then swapRaw = nil end
							elseif EItemType ~= nil and itType == EItemType.Materia and type( invDS._materiais ) == "table" then
								local dup = false
								local hasCureAlready = false
								for _, mat in pairs( invDS._materiais ) do
									if mat ~= nil and mat.itemId == 51100006 then hasCureAlready = true end
									if mat ~= nil and mat.itemId == it.itemId then dup = true; break end
									if mat ~= nil and mat.rawData ~= nil and mat.itemId ~= 51100006 then
										local mr = getNumRarity( mat )
										if mr < oldR then oldR = mr; swapRaw = mat.rawData end
									end
								end
								if dup then
									swapRaw = nil
								elseif it.itemId == 51100006 and ( not hasCureAlready ) and swapRaw ~= nil then
									-- Always swap a non-Cure materia for Cure if we don't have Cure yet!
									oldR = 0
								end
							end

							if swapRaw ~= nil and candR > oldR then
								local sc = 95 + ( candR - oldR ) * 25 + candR * 10
								if sc > bestScore then
									bestScore = sc
									bestChoice = { item = it, amount = 1, swapRaw = swapRaw, rarity = candR, oldRarity = oldR, isWeapon = isWeapon }
								end
							end
						end
					end
				end
			end

			if bestChoice ~= nil then
				if bestChoice.isWeapon then
					bs._ff7fsAiRecentWeaponPicks[ tostring( bestChoice.item.itemId ) ] = clock + 12.0
				end
				pcall( function()
					if bestChoice.swapRaw ~= nil then
						BattleUIStateUtility.setPickupItem( bestChoice.item.rawData, { bestChoice.swapRaw } )
						iam:sendActionEvent( Define.InputActionType.PICKUP_ITEM, EInputEvent.IE_Pressed )
						pcall( ff7fsLog, string.format( "[LayaLoot] UPGRADE%s id=%s rarity=%d > old=%d",
							fromDeathBox and "(DeathBox)" or "", tostring( bestChoice.item.itemId ), bestChoice.rarity, bestChoice.oldRarity ) )
						emitTeleEvent( bs, "LOOT_UPGRADE", string.format( "id=%s r=%d>%d db=%s",
							tostring( bestChoice.item.itemId ), bestChoice.rarity, bestChoice.oldRarity, tostring( fromDeathBox ) ),
							{ item_id = bestChoice.item.itemId, rarity = bestChoice.rarity, old_rarity = bestChoice.oldRarity, deathbox = fromDeathBox } )
					else
						BattleUIStateUtility.setPickupItem( bestChoice.item.rawData, nil, bestChoice.amount )
						iam:sendActionEvent( Define.InputActionType.PICKUP_ITEM, EInputEvent.IE_Pressed )
						pcall( ff7fsLog, string.format( "[LayaLoot] PICKUP%s id=%s amt=%d rarity=%d",
							fromDeathBox and "(DeathBox)" or "", tostring( bestChoice.item.itemId ), bestChoice.amount, bestChoice.rarity ) )
						emitTeleEvent( bs, "LOOT_PICKUP", string.format( "id=%s amt=%d r=%d db=%s",
							tostring( bestChoice.item.itemId ), bestChoice.amount, bestChoice.rarity, tostring( fromDeathBox ) ),
							{ item_id = bestChoice.item.itemId, amount = bestChoice.amount, rarity = bestChoice.rarity, deathbox = fromDeathBox } )
					end
				end )
				return true
			end
			return false
		end

		-- Loot Death Box first if currently open; close it cleanly once no more valuable upgrades remain (or >4s)
		if pickupDS._deathBox ~= nil then
			local picked = trySmartPickFromList( pickupDS._sortedDeathBoxItemList, true )
			if not picked and clock >= ( ( bs._ff7fsAiDeathBoxOpenAt or 0 ) + 1.4 ) then
				local dbObj = pickupDS._deathBox
				bs._ff7fsAiVisitedPois[ "pick_" .. tostring( dbObj ) ] = clock + 180.0
				bs._ff7fsAiVisitedPois[ "cls_pickup_" .. tostring( dbObj ) ] = clock + 180.0
				pcall( function()
					pickupDS:setDeathBox( nil )
					if player.CloseSelectablePickupItem ~= nil then player:CloseSelectablePickupItem() end
				end )
			end
			return
		end

		-- Otherwise grab the best valuable ground items / rarity upgrades nearby!
		local pickedGround = trySmartPickFromList( pickupDS._sortedPickupItemList, false )
		if vacuumingBoxNow then
			if pickedGround then
				bs._ff7fsAiRecentBoxEmptyCount = 0
				bs._ff7fsAiRecentBoxVacuumUntil = math.max( bs._ff7fsAiRecentBoxVacuumUntil or 0, clock + 1.4 )
			elseif vacuumStepLoc == nil then
				bs._ff7fsAiRecentBoxEmptyCount = ( bs._ff7fsAiRecentBoxEmptyCount or 0 ) + 1
				-- Once nothing valuable remains around the opened chest for 5 ticks (~0.6s), release vacuum cleanly!
				if bs._ff7fsAiRecentBoxEmptyCount >= 5 then
					bs._ff7fsAiRecentBoxVacuumUntil = 0
					bs._ff7fsAiRecentBoxEmptyCount = 0
				end
			end
		end
	end

	-- CRITICAL COMBAT FIX: If we want to shoot a gun while holding Melee (eq=3), immediately switch to our loaded gun
	-- (fast 0.45s cooldown!) AND keep slashing with Melee if the enemy is <5.5m away so we NEVER hold ATTACK on a sword doing 0 damage!
	if hasGun and wantGunSlot ~= nil and ( not wantMelee ) and ( wantFire or liveEnemyLoc == nil or cDistM > 2.0 ) and clock >= ( bs._ff7fsAiEquipGunNext or 0 ) then
		pcall( function()
			local invDS = ( bs._scene ~= nil ) and bs._scene._battleInventoryDataStore or nil
			if invDS == nil then return end
			local eq = invDS._equipmentType
			local isPri = ( EEquipmentType ~= nil and eq == EEquipmentType.PrimaryWeapon ) or ( eq == 1 )
			local isSec = ( EEquipmentType ~= nil and eq == EEquipmentType.SecondaryWeapon ) or ( eq == 2 )
			local wantPri = ( wantGunSlot == "primary" )
			local needSwap = ( wantPri and not isPri ) or ( ( not wantPri ) and not isSec )
			if needSwap then
				bs._ff7fsAiEquipGunNext = clock + 0.45
				local iam = InputActionManager and InputActionManager.getInstance and InputActionManager.getInstance() or nil
				if iam ~= nil and Define and Define.InputActionType then
					local act = wantPri and Define.InputActionType.PRIMARY_EQUIP or Define.InputActionType.SECONDARY_EQUIP
					if act ~= nil then
						-- Release ATTACK before swapping weapons so the newly equipped gun receives a fresh IE_Pressed!
						if bs._ff7fsAiFireHeld and Define.InputActionType.ATTACK then
							bs._ff7fsAiFireHeld = false
							pcall( iam.sendActionEventToBattlePlayer, iam, Define.InputActionType.ATTACK, EInputEvent.IE_Released )
						end
						bs._ff7fsAiTriggerCycleUntil = clock + 0.18
						iam:sendActionEvent( act, EInputEvent.IE_Pressed )
					end
				end
			end
		end )
	end
	-- While weapon is still Melee (not activeIsGun) OR mag is empty (ammo == 0), never hold gun ATTACK!
	if wantFire and ( ( not activeIsGun ) or ammo <= 0 ) then
		wantFire = false
		if ( not activeIsGun ) and liveEnemyLoc ~= nil and cDistM < 5.5 then
			wantMelee = true
		end
	end

	-- Refined Player Autopilot actions: Smart Chest/DeathBox/Upgrade Looting, Real Native Potion Healing, Self-Cast Cure Materia, Offensive Materia, Auto-Reload, Sprint, Crouch, ADS, Attack & Parkour
	runSmartLooter( ( not enemyHasLos ) or cDistM > 14.0 )

	-- Helper: find ready Materia action (Cure 51100006 or offensive) using native BattleInventoryUtility.MATERIA_SLOT!
	local function findReadyMateria( wantCure )
		local foundAct, foundItemId, foundSlot = nil, nil, nil
		pcall( function()
			local invDS = ( bs._scene ~= nil ) and bs._scene._battleInventoryDataStore or nil
			local pDS = bs._battlePlayerDataStore
			if invDS == nil or BattleInventoryUtility == nil or BattleInventoryUtility.getMateriaActionBySlot == nil then return end
			local curMp = ( pDS ~= nil and tonumber( pDS._mpAmount ) ) or 99
			local slots = BattleInventoryUtility.MATERIA_SLOT or {
				EStMateriaSlot and EStMateriaSlot.Normal1 or 1,
				EStMateriaSlot and EStMateriaSlot.Normal2 or 2,
				EStMateriaSlot and EStMateriaSlot.Normal3 or 3,
				EStMateriaSlot and EStMateriaSlot.Bangle or 4,
			}
			for _, mSlot in ipairs( slots ) do
				local mat = nil
				if EStMateriaSlot ~= nil and mSlot == EStMateriaSlot.Bangle then
					mat = invDS._bangleMateria
				elseif type( invDS._materiais ) == "table" then
					mat = invDS._materiais[ mSlot ]
				end
				if mat ~= nil and ( mat.isValid == true or mat.rawData ~= nil ) and mat.itemId ~= nil then
					local mid = tonumber( mat.itemId ) or 0
					if mid > 0 then
						local isCure = ( mid == 51100006 )
						local isRaise = ( mid == 51200000 )
						local match = wantCure and isCure or ( ( not wantCure ) and ( not isCure ) and ( not isRaise ) )
						if match then
							local recast = ( type( invDS._materiaisRecastTime ) == "table" and tonumber( invDS._materiaisRecastTime[ mSlot ] ) ) or 0
							local mpCost = 1
							if BattleInventoryUtility.getMateriaMagicPoint ~= nil then
								local okMp, vMp = pcall( BattleInventoryUtility.getMateriaMagicPoint, mid )
								if okMp and tonumber( vMp ) ~= nil then mpCost = tonumber( vMp ) end
							end
							if recast <= 0.1 and curMp >= mpCost then
								local act = BattleInventoryUtility.getMateriaActionBySlot( mSlot )
								if act ~= nil then
									foundAct, foundItemId, foundSlot = act, mid, mSlot
									return
								end
							end
						end
					end
				end
			end
		end )
		return foundAct, foundItemId, foundSlot
	end

	-- 1) SELF-CAST CURE MATERIA (51100006): works BOTH out of combat AND in cover/retreat!
	-- Aims straight down at Laya's own feet (-50 deg pitch) during press+release so the healing circle spawns right under her!
	local cureActReady = findReadyMateria( true )
	local wantCureSelf = ( cureActReady ~= nil ) and ( not openingBoxNow )
		and clock >= ( bs._ff7fsAiHealingUntil or 0 )
		and clock >= ( bs._ff7fsAiCureNext or 0 )
		and bs._ff7fsAiMateriaReleaseAt == nil
		and ( ( ( not enemyHasLos ) and myHp < 82.0 ) or ( myHp < 65.0 and ( cDistM > 6.5 or tactic == "take_cover" or tactic == "retreat" ) and not underFire ) )
	if wantCureSelf then
		pcall( function()
			local iam = InputActionManager and InputActionManager.getInstance and InputActionManager.getInstance() or nil
			if iam == nil then return end
			if bs._ff7fsAiFireHeld and Define.InputActionType.ATTACK then
				bs._ff7fsAiFireHeld = false
				iam:sendActionEventToBattlePlayer( Define.InputActionType.ATTACK, EInputEvent.IE_Released )
			end
			if bs._ff7fsAiMeleeHeld and Define.InputActionType.MELEE_ATTACK then
				bs._ff7fsAiMeleeHeld = false
				iam:sendActionEventToBattlePlayer( Define.InputActionType.MELEE_ATTACK, EInputEvent.IE_Released )
			end
			if bs._ff7fsAiSprintHeld then
				bs._ff7fsAiSprintHeld = false
				if player.RpcS_SetSprint ~= nil then player:RpcS_SetSprint( false ) end
			end
			-- Pitch camera down at own feet so Cure TargetCircleArea drops right under Laya!
			local downRot = FRotator( -50.0, myYawLidar, 0.0 )
			if isValid( pc ) and pc.SetControlRotation ~= nil then pc:SetControlRotation( downRot ) end
			if isValid( player.SpringArm ) and not bs._ff7fsVrSpecActive then
				player.SpringArm:K2_SetRelativeRotation( downRot, false, FHitResult(), true )
			end

			bs._ff7fsAiCureNext = clock + 11.0
			bs._ff7fsAiMateriaAct = cureActReady
			bs._ff7fsAiMateriaIsCure = true
			bs._ff7fsAiMateriaReleaseAt = clock + 0.30
			bs._ff7fsAiCureStandUntil = clock + 3.2
			bs._ff7fsAiHealTrackStartHp = myHp
			bs._ff7fsAiHealTrackCheckAt = clock + 3.5
			iam:sendActionEvent( cureActReady, EInputEvent.IE_Pressed )
			pcall( ff7fsLog, string.format( "[LayaPlayerBot] CURE_SELF! hp=%.0f%%", myHp ) )
			emitTeleEvent( bs, "CURE_SELF", string.format( "hp=%.0f%%", myHp ), { hp_before = math.floor( myHp + 0.5 ) } )
		end )
	end

	-- Keep camera aimed down at feet while holding Cure Materia cast!
	if bs._ff7fsAiMateriaIsCure and bs._ff7fsAiMateriaReleaseAt ~= nil then
		pcall( function()
			local downRot = FRotator( -50.0, myYawLidar, 0.0 )
			if isValid( pc ) and pc.SetControlRotation ~= nil then pc:SetControlRotation( downRot ) end
			if isValid( player.SpringArm ) and not bs._ff7fsVrSpecActive then
				player.SpringArm:K2_SetRelativeRotation( downRot, false, FHitResult(), true )
			end
		end )
	end

	-- 2) Real Native Potion Healing via BattleInventoryUtility.consumeItem(itemId, slotIndex)!
	-- Only drink when SAFE (out of LOS, OR >14m away and not taking fire!) so heals NEVER get cancelled mid-drink!
	local safeToDrink = ( not enemyHasLos ) or ( cDistM > 14.0 and not underFire )
	local wantHealNow = hasPotion and bestHealItemId ~= nil and bestHealSlot ~= nil
		and safeToDrink and ( not wantCureSelf ) and clock >= ( bs._ff7fsAiCureStandUntil or 0 )
		and ( ( ( not enemyHasLos ) and myHp < 82.0 ) or ( myHp < 62.0 and ( tactic == "take_cover" or tactic == "retreat" or cDistM > 14.0 ) ) )
	if wantHealNow and clock >= ( bs._ff7fsAiHealNext or 0 ) and clock >= ( bs._ff7fsAiHealingUntil or 0 ) then
		bs._ff7fsAiHealNext = clock + 4.5
		pcall( function()
			if BattleInventoryUtility ~= nil and BattleInventoryUtility.consumeItem ~= nil then
				-- Release sprint & firing immediately before drinking so the animation never cancels!
				if bs._ff7fsAiSprintHeld then
					bs._ff7fsAiSprintHeld = false
					if player.RpcS_SetSprint ~= nil then player:RpcS_SetSprint( false ) end
				end
				BattleInventoryUtility.consumeItem( bestHealItemId, bestHealSlot )
				bs._ff7fsAiHealingUntil = clock + 3.1
				bs._ff7fsAiHealTrackStartHp = myHp
				bs._ff7fsAiHealTrackCheckAt = clock + 3.6
				pcall( ff7fsLog, string.format( "[LayaPlayerBot] HEALING! item=%s slot=%s hp=%.0f%%",
					tostring( bestHealItemId ), tostring( bestHealSlot ), myHp ) )
				emitTeleEvent( bs, "HEAL_START", string.format( "item=%s slot=%s hp=%.0f%%",
					tostring( bestHealItemId ), tostring( bestHealSlot ), myHp ),
					{ item_id = bestHealItemId, slot = bestHealSlot, hp_before = math.floor( myHp + 0.5 ) } )
			end
		end )
	end

	-- 3) Release active Materia cast OR auto-cast Offensive Materia (Fire/Blizzard/Thunder/Bio/Aero/Water) in mid-range combat!
	if bs._ff7fsAiMateriaReleaseAt ~= nil and clock >= bs._ff7fsAiMateriaReleaseAt then
		local mAct = bs._ff7fsAiMateriaAct
		bs._ff7fsAiMateriaReleaseAt = nil
		bs._ff7fsAiMateriaAct = nil
		bs._ff7fsAiMateriaIsCure = false
		if mAct ~= nil then
			pcall( function()
				local iam = InputActionManager and InputActionManager.getInstance and InputActionManager.getInstance() or nil
				if iam ~= nil then iam:sendActionEvent( mAct, EInputEvent.IE_Released ) end
			end )
		end
	elseif bs._ff7fsAiMateriaReleaseAt == nil and liveEnemyLoc ~= nil and cDistM >= 5.5 and cDistM <= 26.0
		and clock >= ( bs._ff7fsAiMateriaNext or 0 ) and clock >= ( bs._ff7fsAiHealingUntil or 0 ) and not openingBoxNow then
		local offAct, offId, offSlot = findReadyMateria( false )
		if offAct ~= nil then
			pcall( function()
				local iam = InputActionManager and InputActionManager.getInstance and InputActionManager.getInstance() or nil
				if iam == nil then return end
				if bs._ff7fsAiFireHeld and Define.InputActionType.ATTACK then
					bs._ff7fsAiFireHeld = false
					iam:sendActionEventToBattlePlayer( Define.InputActionType.ATTACK, EInputEvent.IE_Released )
				end
				bs._ff7fsAiMateriaNext = clock + 7.5
				bs._ff7fsAiMateriaAct = offAct
				bs._ff7fsAiMateriaIsCure = false
				bs._ff7fsAiMateriaReleaseAt = clock + 0.28
				iam:sendActionEvent( offAct, EInputEvent.IE_Pressed )
				pcall( ff7fsLog, string.format( "[LayaPlayerBot] CAST_MATERIA slot=%s id=%s d=%.1fm", tostring( offSlot ), tostring( offId ), cDistM ) )
			end )
		end
	end

	-- While actively drinking a potion or holding Cure cast, pause sprint/attack/ADS so we don't cancel our own heal!
	if clock < ( bs._ff7fsAiHealingUntil or 0 ) or ( bs._ff7fsAiMateriaIsCure and bs._ff7fsAiMateriaReleaseAt ~= nil ) then
		wantSprint = false
		wantFire = false
		wantMelee = false
		wantAim = false
	end

	-- Smart Auto-Reload: reload immediately on empty mag, OR top up mag (<10) whenever out of combat!
	local needReload = activeIsGun and reserveAmmo > 0 and ( ammo == 0 or ( liveEnemyLoc == nil and ammo < 10 ) )
	if needReload and clock >= ( bs._ff7fsAiReloadNext or 0 ) and clock >= ( bs._ff7fsAiHealingUntil or 0 ) then
		bs._ff7fsAiReloadNext = clock + 1.5
		pcall( function()
			local reloading = ( player.IsGunReloading ~= nil ) and ( player:IsGunReloading() == true ) or false
			if not reloading and player.ReloadEvent ~= nil then
				player:ReloadEvent( true )
				player:ReloadEvent( false )
			end
		end )
	end

	-- Never stay crouched while actively moving or escaping a basement/corner
	if isMoving or clock < ( bs._ff7fsAiEscapeUntil or 0 ) then
		wantCrouch = false
	end

	if wantSprint ~= ( bs._ff7fsAiSprintHeld == true ) then
		bs._ff7fsAiSprintHeld = wantSprint
		pcall( function() if player.RpcS_SetSprint ~= nil then player:RpcS_SetSprint( wantSprint ) end end )
	end
	if wantAim ~= ( bs._ff7fsAiAimHeld == true ) then
		bs._ff7fsAiAimHeld = wantAim
		pcall( function() if player.ChangeAim ~= nil then player:ChangeAim( wantAim ) end end )
	end
	if wantCrouch ~= ( bs._ff7fsAiCrouched == true ) then
		bs._ff7fsAiCrouched = wantCrouch
		pcall( function() if player.CrouchEvent ~= nil then player:CrouchEvent() end end )
	end

	setAttack( wantFire, wantMelee, cDistM < 14.0 )

	-- Native double-jump Parkour / Wall-Climb sequencer (JUMP Pressed -> Released -> Pressed -> Released
	-- while holding forward W=1 + Sprint so StPlayerCharacter_BP triggers Parkour() & MoveClimbWall(true)!)
	local climbingNow = false
	if bs._ff7fsAiClimbStart ~= nil then
		local ct = clock - bs._ff7fsAiClimbStart
		local iam = InputActionManager and InputActionManager.getInstance and InputActionManager.getInstance() or nil
		local jumpAct = Define and Define.InputActionType and Define.InputActionType.JUMP or nil
		if ct <= 1.45 then
			climbingNow = true
			wantCrouch = false
			wantSprint = true
			local wantJumpPress = ( ct < 0.11 ) or ( ct >= 0.20 and ct < 0.42 )
			if iam ~= nil and jumpAct ~= nil and wantJumpPress ~= ( bs._ff7fsAiJumpHeld == true ) then
				bs._ff7fsAiJumpHeld = wantJumpPress
				pcall( iam.sendActionEventToBattlePlayer, iam, jumpAct,
					wantJumpPress and EInputEvent.IE_Pressed or EInputEvent.IE_Released )
			end
			if iam ~= nil then
				pcall( iam.setAxisValue, iam, "W", 1.0 )
				pcall( iam.setAxisValue, iam, "A", 0.0 )
				bs._ff7fsAiAxisHeld = true
			end
			if bs._ff7fsAiClimbUx ~= nil and bs._ff7fsAiClimbUy ~= nil then
				pcall( player.AddMovementInput, player, FVector( bs._ff7fsAiClimbUx, bs._ff7fsAiClimbUy, 0.0 ), 1.0, false )
			end
		else
			bs._ff7fsAiClimbStart = nil
			-- Cleanly reset stuck tracking after a climb so ANTI_STUCK does NOT throw Laya back off the ledge!
			bs._ff7fsAiLastPos = myLoc
			bs._ff7fsAiStuckCheck = clock + 1.45
			bs._ff7fsAiWallBumpTime = 0.0
			bs._ff7fsAiNavNext = 0
			bs._ff7fsAiStuckStreak = 0
			if bs._ff7fsAiJumpHeld and iam ~= nil and jumpAct ~= nil then
				bs._ff7fsAiJumpHeld = false
				pcall( iam.sendActionEventToBattlePlayer, iam, jumpAct, EInputEvent.IE_Released )
			end
			if bs._ff7fsAiAxisHeld and iam ~= nil then
				bs._ff7fsAiAxisHeld = false
				pcall( iam.setAxisValue, iam, "W", 0.0 )
				pcall( iam.setAxisValue, iam, "A", 0.0 )
			end
		end
	elseif wantEvadeJump and clock >= ( bs._ff7fsAiEvadeJumpNext or 0 ) then
		-- Measured, tactical jump only against active gunfire (every 3.8s, never nonstop bunny-hopping!)
		bs._ff7fsAiEvadeJumpNext = clock + 3.8
		pcall( function()
			local iam = InputActionManager and InputActionManager.getInstance and InputActionManager.getInstance() or nil
			if iam ~= nil and Define and Define.InputActionType and Define.InputActionType.JUMP then
				iam:sendActionEventToBattlePlayer( Define.InputActionType.JUMP, EInputEvent.IE_Pressed )
				iam:sendActionEventToBattlePlayer( Define.InputActionType.JUMP, EInputEvent.IE_Released )
			else
				player:Jump()
			end
		end )
	end

	-- Smart Height-Aware Parkour, Clean Single-Jump Window/Low-Prop Hop & LIDAR-Guided Obstacle Detour:
	-- 1) Clean single-jump hop over windows, railings, curbs & low props (<=125cm) WITHOUT slowing down!
	-- 2) Proactive Parkour ONLY on confirmed CLIMBABLE walls (1.4m..3.1m) along our A* route!
	-- 3) ZERO wasted Parkour attempts on un-climbable TALL building walls (>3.2m), doors, or stairs!
	local inCloseCombat = ( liveEnemyLoc ~= nil and cDistM < 7.0 )
	local busyCasting = openingBoxNow or vacuumingBoxNow or cureStandNow or ( clock < ( bs._ff7fsAiHealingUntil or 0 ) )
	if isMoving and not climbingNow and not inCloseCombat and not busyCasting then
		-- Instant clean single-jump hop over windows, low props, or little steps/curbs at her feet!
		-- Also if velocity stalled (bumpedWall) while chest/waist LIDAR is CLEAR (>3.0m), it MUST be a tiny step -> hop forward!
		local stepBumpClearAhead = ( bs._ff7fsAiWallBumpTime or 0 ) >= 0.22
			and ( lidarScan == nil or lidarScan.fwDistM < 0 or lidarScan.fwDistM > 3.0 )
		local needQuickHop = stepBumpClearAhead or ( ( lidarScan ~= nil ) and (
			lidarScan.windowAhead == true
			or lidarScan.kneeBlocked == true
			or ( lidarScan.fwDistM > 0 and lidarScan.fwDistM <= 2.1 and ( lidarScan.fwState == "window" or lidarScan.fwState == "low_prop" ) )
		) )
		if needQuickHop and clock >= ( bs._ff7fsAiQuickHopNext or 0 ) then
			bs._ff7fsAiQuickHopNext = clock + 0.85
			bs._ff7fsAiWallBumpTime = 0.0
			pcall( function()
				local iam = InputActionManager and InputActionManager.getInstance and InputActionManager.getInstance() or nil
				if iam ~= nil and Define and Define.InputActionType and Define.InputActionType.JUMP then
					iam:sendActionEventToBattlePlayer( Define.InputActionType.JUMP, EInputEvent.IE_Pressed )
					iam:sendActionEventToBattlePlayer( Define.InputActionType.JUMP, EInputEvent.IE_Released )
				else
					player:Jump()
				end
			end )
		end

		-- Proactive Parkour ONLY when LIDAR confirms a CLIMBABLE wall (<=3.1m) directly ahead along our A* route!
		local lidarCanClimbAhead = ( lidarScan ~= nil and lidarScan.fwDistM > 0 and lidarScan.fwDistM <= 2.35
			and ( lidarScan.fwState == "low_wall" or lidarScan.fwState == "climb_wall" )
			and ( lidarScan.fwHeight or 0 ) <= 320
			and ( lastRouteNextState == "low_wall" or lastRouteNextState == "climb_wall" ) )
		local lidarNoClimbAhead = ( lidarScan ~= nil and lidarScan.fwDistM > 0 and lidarScan.fwDistM <= 6.5
			and ( lidarScan.fwState == "tall_wall" or lidarScan.fwState == "door" or lidarScan.fwState == "stairs" or ( lidarScan.fwHeight or 0 ) > 320 ) )

		local desiredUx, desiredUy = lastMoveUx or bs._ff7fsAiNavUx, lastMoveUy or bs._ff7fsAiNavUy
		if clock < ( bs._ff7fsAiEscapeUntil or 0 ) then
			desiredUx, desiredUy = bs._ff7fsAiEscapeX, bs._ff7fsAiEscapeY
		end
		local bumpedWall = false
		if desiredUx ~= nil and desiredUy ~= nil and clock >= ( bs._ff7fsAiVelCheckNext or 0 ) then
			bs._ff7fsAiVelCheckNext = clock + 0.12
			local fwdSpd = 350.0
			pcall( function()
				local vel = player:GetVelocity()
				if vel ~= nil then
					fwdSpd = vel.X * desiredUx + vel.Y * desiredUy
				end
			end )
			if fwdSpd < 105.0 then
				bs._ff7fsAiWallBumpTime = ( bs._ff7fsAiWallBumpTime or 0.0 ) + 0.12
				if bs._ff7fsAiWallBumpTime >= 0.35 then
					bumpedWall = true
					bs._ff7fsAiWallBumpTime = 0.0
				end
			else
				bs._ff7fsAiWallBumpTime = 0.0
			end
		end

		if bs._ff7fsAiLastPos == nil then
			bs._ff7fsAiLastPos = myLoc
			bs._ff7fsAiStuckCheck = clock + 1.00
		elseif lidarCanClimbAhead or bumpedWall or clock >= ( bs._ff7fsAiStuckCheck or 0 ) then
			local sdx, sdy = myLoc.X - bs._ff7fsAiLastPos.X, myLoc.Y - bs._ff7fsAiLastPos.Y
			local sdz = myLoc.Z - bs._ff7fsAiLastPos.Z
			-- Count upward climbing (sdz > 65cm) as real progress so we don't interrupt a successful wall climb!
			if ( lidarCanClimbAhead or bumpedWall or ( sdx * sdx + sdy * sdy ) < ( 95.0 * 95.0 ) ) and sdz < 65.0 then
				bs._ff7fsAiStuckStreak = ( bs._ff7fsAiStuckStreak or 0 ) + 1
				-- Check if we already climbed right here within the last 14s (prevent wall-climb loops!)
				local climbedHereRecently = false
				if bs._ff7fsAiLastClimbPos ~= nil and clock < ( ( bs._ff7fsAiLastClimbAt or 0 ) + 14.0 ) then
					local ldx = myLoc.X - bs._ff7fsAiLastClimbPos.X
					local ldy = myLoc.Y - bs._ff7fsAiLastClimbPos.Y
					if ( ldx * ldx + ldy * ldy ) < ( 450.0 * 450.0 ) then
						climbedHereRecently = true
					end
				end
				-- ONLY attempt Parkour Wall-Climb if wall is confirmed climbable (<=3.2m, NOT tall_wall/door/stairs)!
				local allowParkour = ( not lidarNoClimbAhead ) and ( not climbedHereRecently )
					and ( lidarCanClimbAhead or ( bs._ff7fsAiStuckStreak == 1 and lidarScan ~= nil and lidarScan.fwDistM > 0 and lidarScan.fwDistM <= 2.6 and ( lidarScan.fwHeight or 999 ) <= 320 ) )
					and clock >= ( bs._ff7fsAiClimbCooldown or 0 )
				if allowParkour then
					local cux, cuy = lastMoveUx or bs._ff7fsAiNavUx, lastMoveUy or bs._ff7fsAiNavUy
					if cux == nil and activeMoveDest ~= nil then
						local cdx, cdy = activeMoveDest.X - myLoc.X, activeMoveDest.Y - myLoc.Y
						local cm = math.sqrt( cdx * cdx + cdy * cdy )
						if cm > 1.0 then cux, cuy = cdx / cm, cdy / cm end
					end
					if cux == nil then
						local yr = math.rad( myYawLidar )
						cux, cuy = math.cos( yr ), math.sin( yr )
					end
					bs._ff7fsAiClimbUx, bs._ff7fsAiClimbUy = cux, cuy
					bs._ff7fsAiClimbStart = clock
					bs._ff7fsAiClimbStartZ = myLoc.Z
					bs._ff7fsAiLastClimbPos = FVector( myLoc.X, myLoc.Y, myLoc.Z )
					bs._ff7fsAiLastClimbAt = clock
					bs._ff7fsAiClimbCheckAt = clock + 1.65
					bs._ff7fsAiClimbCooldown = clock + 4.2
					local wh = ( lidarScan ~= nil ) and lidarScan.fwHeight or 0
					pcall( ff7fsLog, string.format( "[LayaPlayerBot] parkour double-jump wall-climb! yaw=%.0f z=%.0f wallH=%dcm",
						math.deg( math.atan( cuy, cux ) ), myLoc.Z, wh ) )
					emitTeleEvent( bs, "PARKOUR_CLIMB", string.format( "yaw=%.0f z=%.0f h=%dcm bumped=%s",
						math.deg( math.atan( cuy, cux ) ), myLoc.Z, wh, tostring( bumpedWall ) ), {
						yaw = math.floor( math.deg( math.atan( cuy, cux ) ) + 0.5 ),
						x = math.floor( myLoc.X ), y = math.floor( myLoc.Y ), z = math.floor( myLoc.Z ),
						wall_h = wh, bumped = bumpedWall,
					} )
				else
					-- Un-climbable tall wall / obstacle: mark blocked cell in Local 2.5D Map & detour via A* / widest open LIDAR corridor!
					if desiredUx ~= nil and desiredUy ~= nil and bs._ff7fsAiLocalMap ~= nil then
						local bgx, bgy = lidarCellCoord( myLoc.X + desiredUx * 190.0, myLoc.Y + desiredUy * 190.0 )
						bs._ff7fsAiLocalMap[ lidarCellKey( bgx, bgy ) ] = { state = "dead_end", height = 700, z = myLoc.Z, t = clock }
					end
					bs._ff7fsAiBadSpots = bs._ff7fsAiBadSpots or {}
					if #bs._ff7fsAiBadSpots >= 8 then table.remove( bs._ff7fsAiBadSpots, 1 ) end
					bs._ff7fsAiBadSpots[ #bs._ff7fsAiBadSpots + 1 ] = { x = myLoc.X, y = myLoc.Y, untilT = clock + 25.0 }

					local escDest = activeMoveDest or FVector( myLoc.X + ( -strafeDir ) * 1000.0, myLoc.Y + 600.0, myLoc.Z )
					local ex, ey, rLen = planLocalAStarRoute( bs, myLoc, escDest, lidarScan )
					local okRoute = ( rLen ~= nil and rLen > 0 )
					-- Also verify chosen escape vector isn't pointing into the same blocked direction; if so pick widest open LIDAR ray!
					if ( desiredUx ~= nil and desiredUy ~= nil and ( ex * desiredUx + ey * desiredUy ) > 0.72 ) or not okRoute then
						local bestOpenS, oux, ouy = -1e9, nil, nil
						if lidarScan ~= nil and type( lidarScan.openAngles ) == "table" then
							local gdx, gdy = escDest.X - myLoc.X, escDest.Y - myLoc.Y
							local gm = math.max( 1.0, math.sqrt( gdx * gdx + gdy * gdy ) )
							local gux, guy = gdx / gm, gdy / gm
							for _, r in ipairs( lidarScan.openAngles ) do
								local dotBlocked = ( desiredUx ~= nil ) and ( r.ux * desiredUx + r.uy * desiredUy ) or 0.0
								if r.clearM >= 3.0 and dotBlocked < 0.55 then
									local sc = r.clearM * 0.65 + ( r.ux * gux + r.uy * guy ) * 4.5
									if sc > bestOpenS then
										bestOpenS = sc
										oux, ouy = r.ux, r.uy
									end
								end
							end
						end
						if oux ~= nil then
							ex, ey = oux, ouy
							okRoute = true
						else
							local curRad = math.rad( myYawLidar )
							bs._ff7fsAiEscAlt = -( bs._ff7fsAiEscAlt or 1.0 )
							local deltaRad = ( ( bs._ff7fsAiStuckStreak or 1 ) % 3 == 0 ) and 3.1416 or ( bs._ff7fsAiEscAlt * 2.0 )
							local ang = curRad + deltaRad
							ex, ey = math.cos( ang ), math.sin( ang )
						end
					end
					bs._ff7fsAiStrafeDir = -strafeDir
					bs._ff7fsAiEscapeX = ex
					bs._ff7fsAiEscapeY = ey
					bs._ff7fsAiEscapeUntil = clock + 1.4
					bs._ff7fsAiNavNext = 0
					bs._ff7fsAiPath = nil
					bs._ff7fsAiPathReplanAt = 0
					bs._ff7fsAiFacadeTarget = nil

					-- Only abandon the current POI after 6 consecutive stuck detections (not 3!) so she finishes detouring around a building!
					if ( bs._ff7fsAiStuckStreak or 0 ) >= 6 then
						if bestPoi ~= nil and bestPoi.poiType ~= "supply_drop" then
							bs._ff7fsAiVisitedPois[ bestPoi.uid ] = clock + 75.0
						end
						bs._ff7fsAiLastSeenPos = nil
						bs._ff7fsAiPatrolTarget = pickPatrolWaypoint()
						bs._ff7fsAiPatrolExpire = clock + 16.0
						bs._ff7fsAiStuckStreak = 0
					end
					pcall( ff7fsLog, string.format( "[LayaPlayerBot] detour #%d lidar=%s fw=%.1fm(%s) escYaw=%.0f z=%.0f",
						bs._ff7fsAiStuckStreak or 0, tostring( okRoute ),
						lidarScan and lidarScan.fwDistM or -1, lidarScan and tostring( lidarScan.fwState ) or "?",
						math.deg( math.atan( ey, ex ) ), myLoc.Z ) )
					emitTeleEvent( bs, "ANTI_STUCK", string.format( "#%d lidar=%s fw=%.1fm(%s) escYaw=%.0f x=%.0f y=%.0f z=%.0f",
						bs._ff7fsAiStuckStreak or 0, tostring( okRoute ),
						lidarScan and lidarScan.fwDistM or -1, lidarScan and tostring( lidarScan.fwState ) or "?",
						math.deg( math.atan( ey, ex ) ), myLoc.X, myLoc.Y, myLoc.Z ), {
						streak = bs._ff7fsAiStuckStreak or 0, nav_ok = okRoute,
						fw_m = lidarScan and round1( lidarScan.fwDistM ) or -1,
						fw_st = lidarScan and lidarScan.fwState or "clear",
						esc_yaw = math.floor( math.deg( math.atan( ey, ex ) ) + 0.5 ),
						x = math.floor( myLoc.X ), y = math.floor( myLoc.Y ), z = math.floor( myLoc.Z ),
						tactic = tactic, bumped = bumpedWall,
					} )
				end
			else
				bs._ff7fsAiStuckStreak = 0
			end
			bs._ff7fsAiLastPos = myLoc
			bs._ff7fsAiStuckCheck = clock + 1.00
		end
	elseif not climbingNow then
		bs._ff7fsAiLastPos = nil
		bs._ff7fsAiWallBumpTime = 0.0
	end

	-- Outcome verifiers: check if Heal & Parkour Wall-Climb actually succeeded!
	if bs._ff7fsAiHealTrackCheckAt ~= nil and clock >= bs._ff7fsAiHealTrackCheckAt then
		local hpBefore = bs._ff7fsAiHealTrackStartHp or 0
		bs._ff7fsAiHealTrackCheckAt = nil
		bs._ff7fsAiHealTrackStartHp = nil
		local gained = myHp - hpBefore
		emitTeleEvent( bs, "HEAL_RESULT", string.format( "hp %.0f%% -> %.0f%% (delta=%+.0f%%)", hpBefore, myHp, gained ), {
			hp_before = math.floor( hpBefore + 0.5 ), hp_after = math.floor( myHp + 0.5 ),
			delta = math.floor( gained + 0.5 ), success = ( gained >= 5.0 ),
		} )
	end
	if bs._ff7fsAiClimbCheckAt ~= nil and clock >= bs._ff7fsAiClimbCheckAt then
		local zBefore = bs._ff7fsAiClimbStartZ or myLoc.Z
		bs._ff7fsAiClimbCheckAt = nil
		bs._ff7fsAiClimbStartZ = nil
		local dzGain = myLoc.Z - zBefore
		emitTeleEvent( bs, "PARKOUR_RESULT", string.format( "z %.0f -> %.0f (dz=%+.0fcm)", zBefore, myLoc.Z, dzGain ), {
			z_before = math.floor( zBefore ), z_after = math.floor( myLoc.Z ),
			dz_cm = math.floor( dzGain ), success = ( dzGain >= 90.0 ),
		} )
	end

	-- 1 Hz Structured Tactical Telemetry Frame (status, positions, radar, items, collisions, decisions)
	if clock >= ( bs._ff7fsAiTeleNext or 0 ) then
		bs._ff7fsAiTeleNext = clock + 1.0
		pcall( function()
			if not ConnectionManager or not ConnectionManager.getInstance then return end
			local cm = ConnectionManager.getInstance()
			if cm == nil or cm.sendTelemetry == nil then return end

			if not bs._ff7fsAiTeleMatchStarted then
				bs._ff7fsAiTeleMatchStarted = true
				emitTeleEvent( bs, "MATCH_START", "Laya telemetry recorder active", {
					x = math.floor( myLoc.X ), y = math.floor( myLoc.Y ), z = math.floor( myLoc.Z ),
				} )
			end

			local ar = player:K2_GetActorRotation()
			local myYaw = ( ar ~= nil and ar.Yaw ) or 0.0
			local camPitch = 0.0
			if isValid( player.SpringArm ) then
				local cr = player.SpringArm:K2_GetComponentRotation()
				if cr ~= nil and cr.Pitch ~= nil then camPitch = cr.Pitch end
			end
			local vel = player:GetVelocity()
			local spd = ( vel ~= nil ) and math.sqrt( vel.X * vel.X + vel.Y * vel.Y ) or 0.0
			local fwdSpd = spd
			if vel ~= nil and bs._ff7fsAiNavUx ~= nil and bs._ff7fsAiNavUy ~= nil then
				fwdSpd = vel.X * bs._ff7fsAiNavUx + vel.Y * bs._ff7fsAiNavUy
			end

			local invDS = ( bs._scene ~= nil ) and bs._scene._battleInventoryDataStore or nil
			local pickupDS = ( bs._scene ~= nil ) and bs._scene._battlePickupItemDataStore or nil
			local pDS = bs._battlePlayerDataStore
			local eqType = ( invDS ~= nil and invDS._equipmentType ) or -1
			local priR = ( invDS ~= nil and invDS._primaryGunData ~= nil and tonumber( invDS._primaryGunData.rarity ) ) or 0
			local secR = ( invDS ~= nil and invDS._secondaryGunData ~= nil and tonumber( invDS._secondaryGunData.rarity ) ) or 0

			-- Gather up to 6 closest alive combatants within 120m
			local radarEnemies = {}
			local function addRadarPs( ps )
				if not isValid( ps ) or ps == myPs then return end
				local ch = ps:GetCurrentCharacter()
				if not isValid( ch ) or ch.bHidden == true then return end
				local hp = readHpPct( ch )
				if hp <= 0.5 then return end
				local loc = ch:K2_GetActorLocation()
				if loc == nil then return end
				local dM = dist3D( loc, myLoc )
				if dM > 120.0 then return end
				local toAng = math.deg( math.atan( loc.Y - myLoc.Y, loc.X - myLoc.X ) )
				local relAng = ( ( toAng - myYaw + 180.0 ) % 360.0 ) - 180.0
				local los = false
				if isValid( pc ) and pc.LineOfSightTo ~= nil then
					pcall( function() los = ( pc:LineOfSightTo( ch, FVector( 0.0, 0.0, 0.0 ), false ) == true ) end )
				end
				local firing, eGun = false, false
				pcall( function()
					if ch.IsGunStateFiring ~= nil and ch:IsGunStateFiring() == true then firing = true; eGun = true end
					if not eGun and ch.GetEquipmentType ~= nil then
						local eq = ch:GetEquipmentType()
						if eq == 1 or eq == 2 then eGun = true end
					end
				end )
				radarEnemies[ #radarEnemies + 1 ] = {
					hum = ( ps.bIsABot ~= true ),
					ally = ( ps.TeamId == myTeamId ),
					hp = math.floor( hp + 0.5 ),
					d = round1( dM ),
					ang = math.floor( relAng + 0.5 ),
					dz = math.floor( ( loc.Z or myLoc.Z ) - myLoc.Z ),
					los = los,
					gun = eGun,
					fire = firing,
					x = math.floor( loc.X ),
					y = math.floor( loc.Y ),
					z = math.floor( loc.Z or 0 ),
				}
			end
			if arr.Num ~= nil and arr.Get ~= nil then
				for i = 0, arr:Num() - 1 do pcall( addRadarPs, arr:Get( i ) ) end
			elseif type( arr ) == "table" then
				for _, ps in pairs( arr ) do pcall( addRadarPs, ps ) end
			end
			-- Also include nearby live Monsters in telemetry radar so we can see PvE combat clearly!
			pcall( function()
				local function addRadarMob( mob )
					if not isValid( mob ) or mob.bHidden == true then return end
					local hp = readHpPct( mob )
					if hp <= 0.5 then return end
					local loc = mob:K2_GetActorLocation()
					if loc == nil then return end
					local dM = dist3D( loc, myLoc )
					if dM > 60.0 then return end
					local toAng = math.deg( math.atan( loc.Y - myLoc.Y, loc.X - myLoc.X ) )
					local relAng = ( ( toAng - myYaw + 180.0 ) % 360.0 ) - 180.0
					local los = false
					if isValid( pc ) and pc.LineOfSightTo ~= nil then
						pcall( function() los = ( pc:LineOfSightTo( mob, FVector( 0.0, 0.0, 0.0 ), false ) == true ) end )
					end
					radarEnemies[ #radarEnemies + 1 ] = {
						hum = false, mob = true, ally = false,
						hp = math.floor( hp + 0.5 ), d = round1( dM ),
						ang = math.floor( relAng + 0.5 ), dz = math.floor( ( loc.Z or myLoc.Z ) - myLoc.Z ),
						los = los, gun = false, fire = false,
						x = math.floor( loc.X ), y = math.floor( loc.Y ), z = math.floor( loc.Z or 0 ),
					}
				end
				local mList = myPs.MonstersInBattle
				if mList ~= nil then
					if mList.Num ~= nil and mList.Get ~= nil then
						for i = 0, mList:Num() - 1 do pcall( addRadarMob, mList:Get( i ) ) end
					elseif type( mList ) == "table" then
						for _, m in pairs( mList ) do pcall( addRadarMob, m ) end
					end
				end
			end )
			table.sort( radarEnemies, function( a, b ) return a.d < b.d end )
			while #radarEnemies > 6 do table.remove( radarEnemies ) end

			-- Gather up to 6 closest POIs/Chests/DeathBoxes within 80m
			local radarItems = {}
			for _, poi in ipairs( pois ) do
				if poi.loc ~= nil then
					local dM = dist2D( myLoc, poi.loc )
					if dM <= 80.0 then
						radarItems[ #radarItems + 1 ] = {
							tp = poi.poiType,
							d = round1( dM ),
							x = math.floor( poi.loc.X ),
							y = math.floor( poi.loc.Y ),
							z = math.floor( poi.loc.Z or 0 ),
						}
					end
				end
			end
			table.sort( radarItems, function( a, b ) return a.d < b.d end )
			while #radarItems > 6 do table.remove( radarItems ) end

			local goalM = ( activeMoveDest ~= nil ) and round1( dist2D( myLoc, activeMoveDest ) ) or -1
			cm:sendTelemetry( {
				kind = "frame",
				match_id = tostring( math.floor( bs._ff7fsMatchStartTime or 0 ) ),
				t = round1( clock ),
				bot_on = ( M._playerBotEnabled == true ),
				player = {
					x = math.floor( myLoc.X ), y = math.floor( myLoc.Y ), z = math.floor( myLoc.Z ),
					yaw = math.floor( myYaw + 0.5 ), pitch = math.floor( camPitch + 0.5 ),
					spd = math.floor( spd + 0.5 ), fwd = math.floor( fwdSpd + 0.5 ),
					hp = math.floor( myHp + 0.5 ), eq = eqType, ammo = ammo,
					gun = hasGun, pri_r = priR, sec_r = secR, pot = hasPotion,
					mov = isMoving, spr = wantSprint, crc = wantCrouch,
					fire = wantFire, mel = wantMelee, clmb = climbingNow,
					heal = ( clock < ( bs._ff7fsAiHealingUntil or 0 ) ),
					kills = ( pDS ~= nil and tonumber( pDS._killCount ) ) or 0,
					alive = ( bs._battleDataStore ~= nil and tonumber( bs._battleDataStore._playerCount ) ) or 0,
				},
				zone = {
					inside = insideSafe, dist_m = round1( zoneDistM ),
					shrink = ( zoneInfo.shrinking == true ), wait_s = math.floor( zoneInfo.waitSec or 999 ),
				},
				laya = {
					role = role, tactic = tostring( tactic or "none" ),
					goal_m = goalM,
					gx = activeMoveDest and math.floor( activeMoveDest.X ) or 0,
					gy = activeMoveDest and math.floor( activeMoveDest.Y ) or 0,
					stuck = bs._ff7fsAiStuckStreak or 0,
					uf = underFire,
					pick_n = ( pickupDS ~= nil and type( pickupDS._sortedPickupItemList ) == "table" ) and #pickupDS._sortedPickupItemList or 0,
					db_n = ( pDS ~= nil and type( pDS._deathBoxList ) == "table" ) and #pDS._deathBoxList or 0,
					orn_n = ( pDS ~= nil and type( pDS._ornamentList ) == "table" ) and table.nums( pDS._ornamentList ) or 0,
				},
				map = {
					fw_m = lidarScan and round1( lidarScan.fwDistM ) or -1,
					fw_h = lidarScan and lidarScan.fwHeight or 0,
					fw_st = lidarScan and tostring( lidarScan.fwState ) or "clear",
					free = lidarScan and lidarScan.nFree or 0,
					climb = lidarScan and lidarScan.nClimb or 0,
					tall = lidarScan and lidarScan.nTall or 0,
					r_len = lastRouteLen or 0,
				},
				enemies = radarEnemies,
				items = radarItems,
			} )
		end )
	end
end

-----------------------------------------------------
-- Strategic Multi-Bot Enemy Director:
--   - Encounter size director: 65% (1 enemy), 25% (2), 8% (3), 2% (4)
--   - Fair Free-for-All combat: bots scan ALL other teams (both human player AND other enemy bots)
--     via honest LineOfSightTo so multi-enemy encounters become genuine multi-way fights instead of dogpiling!
-----------------------------------------------------
local function rollEncounterSize()
	local r = math.random( 1, 100 )
	if r <= 65 then return 1 end
	if r <= 90 then return 2 end
	if r <= 98 then return 3 end
	return 4
end

function M.updateEnemyBots( bs, dt )
	local clock = bs._ff7fsBotClock or 0
	local worldCtx = UEDataStore.getWorldContext()
	local gameState = UEDataStore.getGameState()
	local manager = StBattleLibrary.GetBotManager( worldCtx )
	if not isValid( gameState ) or not isValid( manager ) or manager.BotBalancer == nil then return end
	local bots = manager.BotBalancer.BotControllerList
	if bots == nil or bots.Num == nil then return end

	local myPs = UEDataStore.getPlayerState()
	local player = ( myPs ~= nil ) and myPs:GetCurrentCharacter() or nil
	if not isValid( myPs ) or not isValid( player ) then return end
	if myPs:GetPlayerBattleState() ~= EStPlayerBattleState.Battle then return end
	local myLoc = player:K2_GetActorLocation()
	if myLoc == nil then return end
	local myTeamId = myPs.TeamId
	local myHp = readHpPct( player )

	bs._ff7fsLayaBots = bs._ff7fsLayaBots or {}

	-- Refresh Hazard Zone & World POIs (Treasures, Lockers, Chests) periodically
	if clock >= ( bs._ff7fsLayaWorldScanNext or 0 ) then
		bs._ff7fsLayaWorldScanNext = clock + 2.5
		bs._ff7fsLayaZoneInfo = readZoneInfo( gameState )
		bs._ff7fsLayaPois = scanWorldPois( gameState, bs )
	end
	local zoneInfo = bs._ff7fsLayaZoneInfo or { valid = false }
	local pois = bs._ff7fsLayaPois or {}

	-- Re-scan ALL visible alive enemy bots (up to 320m so encounter director can pull 2-4 organically via NavMesh)
	if clock >= ( bs._ff7fsLayaBotScanNext or 0 ) then
		bs._ff7fsLayaBotScanNext = clock + 0.5
		local candidates = {}
		local count = bots:Num()
		for i = 0, count - 1 do
			local ctrl = bots:Get( i )
			local bPs = ( ctrl ~= nil ) and ctrl.PlayerState or nil
			if isValid( bPs ) and bPs.TeamId ~= myTeamId then
				local pawn = nil
				pcall( function() pawn = bPs:GetCurrentCharacter() end )
				if isValid( pawn ) and not pawn.bHidden then
					local hpPct = readHpPct( pawn )
					if hpPct > 0.5 then
						local loc = pawn:K2_GetActorLocation()
						if loc ~= nil then
							local dM = dist3D( loc, myLoc )
							if dM <= 320.0 then
								candidates[ #candidates + 1 ] = {
									idx = i,
									key = tostring( ctrl ),
									ctrl = ctrl,
									pawn = pawn,
									teamId = bPs.TeamId,
									loc = loc,
									distM = dM,
									hp = hpPct,
								}
							end
						end
					end
				end
			end
		end
		table.sort( candidates, function( a, b ) return a.distM < b.distM end )

		-- Encounter Director (65% -> 1, 25% -> 2, 8% -> 3, 2% -> 4)
		-- Rolls a new encounter target size whenever a bot enters encounter range (<70m) after cooldown
		local nearestDistM = ( #candidates > 0 ) and candidates[ 1 ].distM or 999.0
		if nearestDistM < 70.0 and clock >= ( bs._ff7fsLayaEncounterNext or 0 ) then
			local targetN = rollEncounterSize()
			bs._ff7fsLayaEncounterTarget = targetN
			bs._ff7fsLayaEncounterOrigin = FVector( myLoc.X, myLoc.Y, myLoc.Z )
			bs._ff7fsLayaEncounterUntil = clock + 38.0
			bs._ff7fsLayaEncounterNext = clock + 45.0
			pcall( ff7fsLog, string.format( "[LayaEncounter] rolled target=%d (available=%d nearest=%.1fm)", targetN, #candidates, nearestDistM ) )
			pcall( function()
				if ConnectionManager and ConnectionManager.getInstance and ConnectionManager.getInstance().sendDiagLog then
					ConnectionManager.getInstance():sendDiagLog( "LAYA_ENCOUNTER",
						string.format( "rolled=%d visible_bots=%d nearest=%.1fm", targetN, #candidates, nearestDistM ) )
				end
			end )
		elseif clock > ( bs._ff7fsLayaEncounterUntil or 0 ) then
			bs._ff7fsLayaEncounterTarget = 1
		end

		local encounterLimit = bs._ff7fsLayaEncounterTarget or 1
		local activeSet = {}
		local activeList = {}
		local limit = math.min( 4, #candidates )
		for k = 1, limit do
			local c = candidates[ k ]
			activeSet[ c.key ] = true
			local st = bs._ff7fsLayaBots[ c.key ]
			if st == nil then
				st = {
					idx = c.idx,
					key = c.key,
					style = BOT_STYLES[ ( c.idx % #BOT_STYLES ) + 1 ],
					visitedPois = {},
					strafeDir = ( ( c.idx % 2 ) == 0 ) and 1.0 or -1.0,
					tactic = nil,
				}
				bs._ff7fsLayaBots[ c.key ] = st
			end
			st.ctrl = c.ctrl
			st.pawn = c.pawn
			st.teamId = c.teamId
			st.hp = c.hp
			st.idx = c.idx
			st.rankInArea = k
			-- Slots 1..encounterLimit may engage the encounter area; extra bots focus on loot/zone/other bots!
			st.inEncounter = ( k <= encounterLimit )
			activeList[ #activeList + 1 ] = st
		end

		-- Cleanly release inputs on bots that died, hid, or left the active pool
		for k, st in pairs( bs._ff7fsLayaBots ) do
			if not activeSet[ k ] then
				releaseBotStateInputs( st, st.pawn )
				st.pawn = nil
				st.ctrl = nil
				st.targetPawn = nil
				if clock - ( st.lastActiveAt or 0 ) > 30.0 then
					bs._ff7fsLayaBots[ k ] = nil
				end
			end
		end
		bs._ff7fsLayaActiveList = activeList
	end

	local activeList = bs._ff7fsLayaActiveList
	if activeList == nil or #activeList == 0 then return end

	-- Build unified list of ALL living, visible combatants (human player + all active bots) for fair Free-for-All!
	local combatants = {}
	if myHp > 0.5 then
		combatants[ #combatants + 1 ] = {
			pawn = player,
			teamId = myTeamId,
			loc = myLoc,
			hp = myHp,
			isHuman = true,
		}
	end
	for _, st in ipairs( activeList ) do
		if isValid( st.pawn ) and not st.pawn.bHidden then
			local loc = st.pawn:K2_GetActorLocation()
			local hp = readHpPct( st.pawn )
			if loc ~= nil and hp > 0.5 then
				st.cachedLoc = loc
				st.hp = hp
				combatants[ #combatants + 1 ] = {
					pawn = st.pawn,
					teamId = st.teamId,
					loc = loc,
					hp = hp,
					isHuman = false,
				}
			end
		end
	end

	-- Count how many bots are currently focusing the human player (anti-dogpile fairness!)
	local humanAttackers = 0
	for _, st in ipairs( activeList ) do
		if st.hasLos and st.targetIsHuman then
			humanAttackers = humanAttackers + 1
		end
	end

	-- Round-robin Laya CPU polling (1 request in-flight at a time, every 0.55s; bots with LOS get priority!)
	local pollCandidate = nil
	if clock >= ( bs._ff7fsLayaGlobalPollNext or 0 ) and not bs._ff7fsLayaPollInFlight then
		local bestScore = -1
		for _, st in ipairs( activeList ) do
			if isValid( st.pawn ) and not st.pawn.bHidden then
				local age = clock - ( st.lastPollAt or -10.0 )
				local minInterval = st.hasLos and 0.95 or 2.2
				if age >= minInterval then
					local score = age + ( st.hasLos and 10.0 or 0.0 ) + ( st.outsideSafe and 3.0 or 0.0 )
					if score > bestScore then
						bestScore = score
						pollCandidate = st
					end
				end
			end
		end
	end

	-- Tick every active bot with honest Free-for-All perception, NavMesh pathfinding & combat execution!
	for _, st in ipairs( activeList ) do
		local botPawn = st.pawn
		local botCtrl = st.ctrl
		local bLoc = st.cachedLoc
		if not isValid( botPawn ) or botPawn.bHidden or bLoc == nil or ( st.hp or 0 ) <= 0.5 then
			releaseBotStateInputs( st, botPawn )
		else
			st.lastActiveAt = clock

			-- Honest Free-for-All perception check (4 Hz per bot): scans BOTH other bots AND the human player!
			if clock >= ( st.losNext or 0 ) then
				st.losNext = clock + 0.25

				local bestTarget, bestDistM, bestEffScore = nil, 999.0, 9999.0
				local bestHasLos, bestHeard = false, false

				for _, cand in ipairs( combatants ) do
					if cand.pawn ~= botPawn and cand.teamId ~= st.teamId then
						local hasLos, heard, dM = checkHonestPerception( botCtrl, botPawn, cand.pawn, bLoc, cand.loc )
						if hasLos or heard then
							local eff = dM
							-- Fairness (anti-dogpile):
							-- 1) If encounter rolled 1 (65%) and this is an extra bot (#2..4), strongly avoid piling onto the human
							-- 2) If another bot is already engaging the human and a rival bot is also visible, favor bot-vs-bot!
							if cand.isHuman then
								if not st.inEncounter then
									eff = eff * 3.0
								elseif humanAttackers >= 1 and not st.targetIsHuman then
									eff = eff * 1.9
								end
							else
								-- Slight natural incentive to fight nearby rival bots in multi-enemy encounters
								eff = eff * 0.85
							end
							if not hasLos then eff = eff + 8.0 end
							if eff < bestEffScore then
								bestEffScore = eff
								bestTarget = cand
								bestDistM = dM
								bestHasLos = hasLos
								bestHeard = heard
							end
						end
					end
				end

				if bestTarget ~= nil then
					st.targetPawn = bestTarget.pawn
					st.targetLoc = bestTarget.loc
					st.targetHp = bestTarget.hp
					st.targetIsHuman = bestTarget.isHuman
					st.hasLos = bestHasLos
					st.heard = bestHeard
					st.lastSeenPos = FVector( bestTarget.loc.X, bestTarget.loc.Y, bestTarget.loc.Z )
					st.lastSeenAt = clock
					st.perceivedDistM = bestDistM
				else
					st.hasLos = false
					st.heard = false
					st.perceivedDistM = 999.0
					-- Clear dead/invalid target reference
					if not isValid( st.targetPawn ) or st.targetPawn.bHidden then
						st.targetPawn = nil
						st.targetIsHuman = false
					end
				end

				local insideSafe, zoneDistM = isPointInsideSafe( bLoc, zoneInfo )
				st.outsideSafe = ( not insideSafe )
				st.zoneDistM = zoneDistM

				-- Find best unvisited Treasure/Locker/Chest POI inside the safe zone
				local bestPoi, bestPoiDist = nil, 160.0
				for _, poi in ipairs( pois ) do
					local visUntil = st.visitedPois[ poi.uid ] or 0
					if clock >= visUntil then
						local poiSafe = isPointInsideSafe( poi.loc, zoneInfo )
						if poiSafe or not zoneInfo.valid then
							local pd = dist2D( bLoc, poi.loc )
							local effDist = pd / ( poi.priority or 1 )
							if pd < 160.0 and effDist < bestPoiDist then
								bestPoi = poi
								bestPoiDist = effDist
							end
						end
					end
				end
				st.bestPoi = bestPoi
				st.poiDistM = ( bestPoi ~= nil ) and dist2D( bLoc, bestPoi.loc ) or 999.0

				local ammo = 20
				local hasPotion = false
				pcall( function()
					if botPawn.GetActiveGunAmmoCountInGun ~= nil then
						ammo = tonumber( botPawn:GetActiveGunAmmoCountInGun() ) or 20
					end
					if botPawn.CanUseBattleConsumeItem ~= nil then
						hasPotion = ( botPawn:CanUseBattleConsumeItem( 61201000 ) == true )
							or ( botPawn:CanUseBattleConsumeItem( 61101000 ) == true )
					end
				end )
				st.ammo = ammo
				st.hasPotion = hasPotion
			end

			-- If encounter rolled 2..4 and this bot is a selected participant arriving from afar (60..280m),
			-- let it organically hear the distant gunfire and move toward the encounter region via NavMesh!
			local convergingToFight = false
			if st.inEncounter and ( bs._ff7fsLayaEncounterTarget or 1 ) >= 2
			and clock < ( bs._ff7fsLayaEncounterUntil or 0 )
			and bs._ff7fsLayaEncounterOrigin ~= nil
			and not st.hasLos and not st.outsideSafe then
				local dEnc = dist2D( bLoc, bs._ff7fsLayaEncounterOrigin )
				if dEnc > 42.0 and dEnc < 280.0 then
					convergingToFight = true
					st.lastSeenPos = bs._ff7fsLayaEncounterOrigin
					st.lastSeenAt = clock - 3.0
				end
			end

			-- Dispatch async Laya decision if this bot was chosen in round-robin
			if pollCandidate == st and ConnectionManager and ConnectionManager.getInstance then
				bs._ff7fsLayaGlobalPollNext = clock + 0.55
				bs._ff7fsLayaPollInFlight = true
				st.lastPollAt = clock
				local lastSeenAge = ( st.lastSeenAt ~= nil ) and ( clock - st.lastSeenAt ) or 999.0
				local lastSeenDist = ( st.lastSeenPos ~= nil ) and dist2D( bLoc, st.lastSeenPos ) or 999.0
				local payload = {
					role = "enemy",
					hp = math.floor( st.hp + 0.5 ),
					player_hp = st.hasLos and math.floor( ( st.targetHp or 100.0 ) + 0.5 ) or 100,
					enemy_dist_m = math.floor( ( st.perceivedDistM or 999.0 ) * 10.0 + 0.5 ) / 10.0,
					has_los = ( st.hasLos == true ),
					last_seen_age_s = math.floor( lastSeenAge * 10.0 + 0.5 ) / 10.0,
					last_seen_dist_m = math.floor( lastSeenDist * 10.0 + 0.5 ) / 10.0,
					outside_safe = ( st.outsideSafe == true ),
					zone_shrinking = ( zoneInfo.shrinking == true ),
					zone_wait_s = math.floor( ( zoneInfo.waitSec or 999.0 ) + 0.5 ),
					zone_dist_m = math.floor( ( st.zoneDistM or 0.0 ) + 0.5 ),
					poi_dist_m = math.floor( ( st.poiDistM or 999.0 ) + 0.5 ),
					poi_type = ( st.bestPoi ~= nil ) and st.bestPoi.poiType or "none",
					ammo = st.ammo or 20,
					has_potion = ( st.hasPotion == true ),
					style = st.style,
				}
				pcall( function()
					ConnectionManager.getInstance():requestAiDecision( payload, function( ok, parsed )
						bs._ff7fsLayaPollInFlight = false
						if ok and type( parsed ) == "table" and type( parsed.tactic ) == "string" and #parsed.tactic > 0 then
							if st.tactic ~= parsed.tactic then
								if M.notifyActivity ~= nil then M.notifyActivity( 2.8, true ) end
								local tgtTag = st.hasLos and ( st.targetIsHuman and "HUMAN" or "BOT" ) or "NONE"
								pcall( ff7fsLog, string.format( "[LayaStrat] bot=%d(%s) tactic=%s tgt=%s los=%s hp=%d%% zoneOut=%s poi=%s(%.0fm)",
									st.idx, st.style, parsed.tactic, tgtTag, tostring( payload.has_los ), payload.hp,
									tostring( payload.outside_safe ), payload.poi_type, payload.poi_dist_m ) )
								if clock >= ( bs._ff7fsLayaStratDiagNext or 0 ) and ( tgtTag == "BOT" or parsed.tactic == "rotate_zone" or parsed.tactic == "loot" or parsed.tactic == "ambush" or parsed.tactic == "snipe" or parsed.tactic == "take_cover" ) then
									bs._ff7fsLayaStratDiagNext = clock + 4.0
									pcall( function()
										ConnectionManager.getInstance():sendDiagLog( "LAYA_STRAT",
											string.format( "bot=%d(%s) tactic=%s tgt=%s hp=%d%% zoneOut=%s poi=%s(%.0fm)",
												st.idx, st.style, parsed.tactic, tgtTag, payload.hp,
												tostring( payload.outside_safe ), payload.poi_type, payload.poi_dist_m ) )
									end )
								end
							end
							st.tactic = parsed.tactic
						end
					end )
				end )
			end

			-- Execute the bot's current Laya strategy cleanly against its HONEST target (human OR rival bot!)
			local tactic = st.tactic
			if tactic == nil then
				if st.outsideSafe and zoneInfo.shrinking then
					tactic = "rotate_zone"
				elseif st.hasLos then
					tactic = ( ( st.perceivedDistM or 99 ) < 10.0 ) and "attack" or "flank"
				elseif convergingToFight then
					tactic = "hunt"
				elseif st.bestPoi ~= nil then
					tactic = "loot"
				else
					tactic = "ambush"
				end
			end

			if clock >= ( st.strafeFlip or 0 ) then
				st.strafeFlip = clock + 1.4
				st.strafeDir = -( st.strafeDir or 1.0 )
			end
			local sDir = st.strafeDir or 1.0

			local wantSprint, wantAim, wantGun, wantMelee, wantCrouch, wantEvadeJump = false, false, false, false, false, false
			local liveTgtLoc = ( st.hasLos and isValid( st.targetPawn ) ) and st.targetPawn:K2_GetActorLocation() or nil
			local combatTarget = liveTgtLoc or st.lastSeenPos
			local cDistM = ( liveTgtLoc ~= nil ) and dist3D( bLoc, liveTgtLoc ) or ( ( st.lastSeenPos ~= nil ) and dist2D( bLoc, st.lastSeenPos ) or 999.0 )

			local function aimAtLoc( tgt )
				local adx, ady = tgt.X - bLoc.X, tgt.Y - bLoc.Y
				local adz = ( tgt.Z + 25.0 ) - ( bLoc.Z + 25.0 )
				local h = math.sqrt( adx * adx + ady * ady )
				if h < 1.0 then return end
				local yaw = math.deg( math.atan( ady, adx ) )
				local pitch = math.max( -35.0, math.min( 35.0, math.deg( math.atan( adz, h ) ) ) )
				pcall( botPawn.K2_SetActorRotation, botPawn, FRotator( 0.0, yaw, 0.0 ), false )
				if isValid( botCtrl ) and botCtrl.SetControlRotation ~= nil then
					pcall( botCtrl.SetControlRotation, botCtrl, FRotator( pitch, yaw, 0.0 ) )
				end
			end

			-- Update AI Focus & Blackboard to the bot's HONEST target (human OR rival bot!)
			if isValid( botCtrl ) and clock >= ( st.bbNext or 0 ) then
				st.bbNext = clock + 0.5
				if st.hasLos and isValid( st.targetPawn ) then
					pcall( function()
						if botCtrl.Blackboard ~= nil then botCtrl.Blackboard:SetValueAsObject( "AttackTargetCharacter", st.targetPawn ) end
						if botCtrl.K2_SetFocus ~= nil then botCtrl:K2_SetFocus( st.targetPawn ) end
					end )
				else
					pcall( function()
						if botCtrl.K2_ClearFocus ~= nil then botCtrl:K2_ClearFocus() end
					end )
				end
			end

			if tactic == "rotate_zone" and zoneInfo.valid then
				local safeDest = pickSafeDestination( bLoc, zoneInfo )
				wantSprint = true
				moveSmartNav( st, botCtrl, botPawn, bLoc, safeDest, true, clock )
				if liveTgtLoc ~= nil and cDistM < 28.0 then
					aimAtLoc( liveTgtLoc )
					wantGun = true
					wantAim = true
				end
			elseif tactic == "loot" and st.bestPoi ~= nil then
				local poi = st.bestPoi
				local pd = dist2D( bLoc, poi.loc )
				if pd > 3.2 then
					wantSprint = ( pd > 10.0 )
					moveSmartNav( st, botCtrl, botPawn, bLoc, poi.loc, wantSprint, clock )
				else
					if isValid( botCtrl ) and botCtrl.StopMovement ~= nil then pcall( botCtrl.StopMovement, botCtrl ) end
					aimAtLoc( poi.loc )
					wantMelee = ( poi.poiType == "chest" )
					st.visitedPois[ poi.uid ] = clock + 90.0
					pcall( function()
						if botPawn.PossessItem ~= nil then botPawn:PossessItem( 61101000, 1, false ) end
					end )
					pcall( ff7fsLog, string.format( "[LayaStrat] bot=%d looted %s (%s)", st.idx, poi.poiType, poi.uid ) )
				end
				if liveTgtLoc ~= nil and cDistM < 25.0 then
					aimAtLoc( liveTgtLoc )
					wantGun = ( cDistM >= 4.8 )
					wantMelee = ( cDistM < 4.8 )
				end
			elseif tactic == "ambush" then
				if isValid( botCtrl ) and botCtrl.StopMovement ~= nil then pcall( botCtrl.StopMovement, botCtrl ) end
				wantCrouch = ( liveTgtLoc == nil )
				if liveTgtLoc ~= nil then
					aimAtLoc( liveTgtLoc )
					wantMelee = ( cDistM < 5.0 )
					wantGun = ( not wantMelee ) and ( cDistM < 45.0 )
					wantAim = wantGun
				elseif st.lastSeenPos ~= nil then
					aimAtLoc( st.lastSeenPos )
				elseif st.bestPoi ~= nil then
					aimAtLoc( st.bestPoi.loc )
				end
			elseif tactic == "snipe" and liveTgtLoc ~= nil then
				if isValid( botCtrl ) and botCtrl.StopMovement ~= nil then pcall( botCtrl.StopMovement, botCtrl ) end
				wantCrouch = ( cDistM > 22.0 )
				aimAtLoc( liveTgtLoc )
				wantAim = true
				wantGun = ( cDistM < 88.0 )
			elseif tactic == "take_cover" then
				if liveTgtLoc ~= nil then
					local dx, dy = liveTgtLoc.X - bLoc.X, liveTgtLoc.Y - bLoc.Y
					local mag = math.max( 1.0, math.sqrt( dx * dx + dy * dy ) )
					local ux, uy = dx / mag, dy / mag
					local cx, cy = ( -uy * sDir ) * 0.85 - ux * 0.55, ( ux * sDir ) * 0.85 - uy * 0.55
					local cm = math.max( 0.01, math.sqrt( cx * cx + cy * cy ) )
					wantSprint = true
					pcall( botPawn.AddMovementInput, botPawn, FVector( cx / cm, cy / cm, 0.0 ), 1.0, false )
					wantEvadeJump = true
				else
					if isValid( botCtrl ) and botCtrl.StopMovement ~= nil then pcall( botCtrl.StopMovement, botCtrl ) end
					wantCrouch = true
				end
			elseif tactic == "retreat" and combatTarget ~= nil then
				local dx, dy = combatTarget.X - bLoc.X, combatTarget.Y - bLoc.Y
				local mag = math.max( 1.0, math.sqrt( dx * dx + dy * dy ) )
				local ux, uy = dx / mag, dy / mag
				wantSprint = ( cDistM >= 14.0 )
				local rx, ry = ( -ux ) + ( -uy * sDir * 0.65 ), ( -uy ) + ( ux * sDir * 0.65 )
				local rm = math.max( 0.01, math.sqrt( rx * rx + ry * ry ) )
				pcall( botPawn.AddMovementInput, botPawn, FVector( rx / rm, ry / rm, 0.0 ), 1.0, false )
				wantEvadeJump = true
				if liveTgtLoc ~= nil and cDistM < 24.0 then
					aimAtLoc( liveTgtLoc )
					wantMelee = ( cDistM < 4.8 )
					wantGun = ( not wantMelee )
					wantAim = wantGun
				end
			elseif tactic == "hunt" and combatTarget ~= nil then
				wantSprint = ( cDistM > 14.0 )
				moveSmartNav( st, botCtrl, botPawn, bLoc, combatTarget, wantSprint, clock )
				if liveTgtLoc ~= nil then
					aimAtLoc( liveTgtLoc )
					wantMelee = ( cDistM < 5.5 )
					wantGun = ( not wantMelee ) and ( cDistM < 45.0 )
					wantAim = wantGun and ( cDistM > 9.0 )
				end
			elseif ( tactic == "flank" or tactic == "attack" ) and liveTgtLoc ~= nil then
				local dx, dy = liveTgtLoc.X - bLoc.X, liveTgtLoc.Y - bLoc.Y
				local mag = math.max( 1.0, math.sqrt( dx * dx + dy * dy ) )
				local ux, uy = dx / mag, dy / mag
				aimAtLoc( liveTgtLoc )
				local mx, my = 0.0, 0.0
				if tactic == "flank" then
					local fwd = ( cDistM > 16.0 ) and 0.45 or ( ( cDistM < 6.5 ) and -0.35 or 0.15 )
					mx, my = ( -uy * sDir ) + ux * fwd, ( ux * sDir ) + uy * fwd
					wantEvadeJump = true
				else
					if cDistM > 14.0 then
						mx, my = ux + ( -uy * sDir * 0.50 ), uy + ( ux * sDir * 0.50 )
					else
						mx, my = ( -uy * sDir * 0.88 ) + ux * 0.42, ( ux * sDir * 0.88 ) + uy * 0.42
					end
				end
				local mm = math.max( 0.01, math.sqrt( mx * mx + my * my ) )
				pcall( botPawn.AddMovementInput, botPawn, FVector( mx / mm, my / mm, 0.0 ), 1.0, false )
				wantMelee = ( cDistM < 5.5 )
				wantGun = ( not wantMelee ) and ( cDistM < 45.0 )
				wantAim = wantGun
			elseif zoneInfo.valid and st.outsideSafe then
				moveSmartNav( st, botCtrl, botPawn, bLoc, pickSafeDestination( bLoc, zoneInfo ), true, clock )
			end

			setBotCrouch( st, botPawn, wantCrouch )

			if st.hp < 50.0 and ( ( not st.hasLos ) or cDistM > 8.0 ) and clock >= ( st.healNext or 0 ) then
				st.healNext = clock + 4.0
				pcall( function()
					if botPawn.UseBattleConsumeItem ~= nil and botPawn.CanUseBattleConsumeItem ~= nil then
						for _, pid in ipairs( { 61201000, 61101000 } ) do
							if botPawn:CanUseBattleConsumeItem( pid ) == true then
								if botPawn:UseBattleConsumeItem( pid ) == true then break end
							end
						end
					end
				end )
			end

			if ( wantGun or tactic == "take_cover" ) and clock >= ( st.reloadNext or 0 ) then
				st.reloadNext = clock + 1.2
				pcall( function()
					local ammo = ( botPawn.GetActiveGunAmmoCountInGun ~= nil ) and botPawn:GetActiveGunAmmoCountInGun() or 1
					local reloading = ( botPawn.IsGunReloading ~= nil ) and ( botPawn:IsGunReloading() == true ) or false
					if ammo == 0 and not reloading and botPawn.ReloadEvent ~= nil then
						botPawn:ReloadEvent( true )
						botPawn:ReloadEvent( false )
					end
				end )
			end

			if wantSprint ~= ( st.sprintHeld == true ) then
				st.sprintHeld = wantSprint
				pcall( function() if botPawn.RpcS_SetSprint ~= nil then botPawn:RpcS_SetSprint( wantSprint ) end end )
			end
			if wantAim ~= ( st.aimHeld == true ) then
				st.aimHeld = wantAim
				pcall( function() if botPawn.ChangeAim ~= nil then botPawn:ChangeAim( wantAim ) end end )
			end

			local gunPeriod = ( tactic == "snipe" ) and 0.55 or 0.95
			local gunOnLen = ( tactic == "snipe" ) and 0.25 or 0.85
			local gunNow = wantGun and ( ( clock % gunPeriod ) < gunOnLen )
			if gunNow ~= ( st.gunHeld == true ) then
				st.gunHeld = gunNow
				pcall( function() if botPawn.GunAttack ~= nil then botPawn:GunAttack( 0, gunNow ) end end )
			end

			local meleeNow = wantMelee and ( ( clock % 0.38 ) < 0.20 )
			if meleeNow ~= ( st.meleeHeld == true ) then
				st.meleeHeld = meleeNow
				pcall( function()
					if meleeNow and botPawn.MeleeAttackByAimLock ~= nil and cDistM < 5.0 then
						botPawn:MeleeAttackByAimLock( 0 )
					end
					if botPawn.MeleeAttackEvent ~= nil then
						botPawn:MeleeAttackEvent( meleeNow )
					end
				end )
			end

			if wantEvadeJump and clock >= ( st.evadeJumpNext or 0 ) then
				st.evadeJumpNext = clock + 1.9
				pcall( function()
					if botPawn.JumpEvent ~= nil then
						botPawn:JumpEvent( true )
						botPawn:JumpEvent( false )
					elseif botPawn.Jump ~= nil then
						botPawn:Jump()
					end
				end )
			end
		end
	end
end

-----------------------------------------------------
-- [FF7FS local preservation] Discrete Animated Laya Indicator in VR Battle Menu
-- Uses native UE 4.25 PF_B8G8R8A8 UTexture2D assets embedded into pakchunk9976_luamod:
--   T_Ff7fsLayaMarkRed0000000001 (128x128 SDF tintable Laya mark)
--   T_Ff7fsLayaGlowRed0000000001 (128x128 soft tintable radial aura)
-- Shown in the bottom-right corner of the VR Battle Menu (Left Menu HUD / Battle Options),
-- rotating calmly in neutral gray and flashing crimson red with radial glow ONLY when Laya
-- actually makes a decision, then smoothly returning to gray.
-----------------------------------------------------
local LAYA_MARK_TEX_PATH = "/Game/2dAsset/Effect/Texture/Battle/EffectTransitionFlash/T_Ff7fsLayaMarkRed0000000001.T_Ff7fsLayaMarkRed0000000001"
local LAYA_GLOW_TEX_PATH = "/Game/2dAsset/Effect/Texture/Battle/EffectTransitionFlash/T_Ff7fsLayaGlowRed0000000001.T_Ff7fsLayaGlowRed0000000001"

M._hud = M._hud or {
	root = nil,
	glowImg = nil,
	markImg = nil,
	clock = 0.0,
	angle = 0.0,
	fade = 0.0,
	pulse = 0.0,
	activeUntil = 0.0,
	tickRegistered = false,
	loggedInit = false,
	nextCreateTry = 0.0,
}

local function isVrBattleMenuVisible()
	local visible = false
	pcall( function()
		if ff7fsIsVrUiCursorMode ~= nil and ff7fsIsVrUiCursorMode() == true then
			visible = true
		elseif ff7fsReadVrUiCursorMode ~= nil and ff7fsReadVrUiCursorMode() == true then
			visible = true
		end
	end )
	if not visible then
		pcall( function()
			if WindowManager ~= nil and WindowManager.getInstance ~= nil then
				local wn = WindowManager.getInstance():getCurrentWindowName()
				if wn ~= nil and wn ~= "" and wn ~= "BattleMainUIWindow" then
					visible = true
				end
			end
		end )
	end
	return visible
end

local function ensureHudWidget()
	local h = M._hud
	if h.root ~= nil and slua ~= nil and slua.isValid( h.root ) then
		local inVp = false
		pcall( function() inVp = h.root:IsInViewport() end )
		if inVp and h.markImg ~= nil and slua.isValid( h.markImg ) then
			return true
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
		local bg = root:FindWidget( "background" )
		if bg == nil then return end
		local canvas = bg:GetParent()
		if canvas == nil then return end

		bg:SetVisibility( ESlateVisibility.Collapsed )
		root:SetVisibility( ESlateVisibility.HitTestInvisible )
		canvas:SetVisibility( ESlateVisibility.HitTestInvisible )

		local markTex = slua.loadObject( LAYA_MARK_TEX_PATH )
		local glowTex = slua.loadObject( LAYA_GLOW_TEX_PATH )
		local usedNative = ( markTex ~= nil )
		if markTex == nil then
			markTex = slua.loadObject( "/Game/2dAsset/Effect/Texture/Lobby/BoxCrate/T_EffectLightCircle.T_EffectLightCircle" )
				or slua.loadObject( "/Engine/EngineResources/WhiteSquareTexture.WhiteSquareTexture" )
		end
		if glowTex == nil then
			glowTex = slua.loadObject( "/Game/2dAsset/Effect/Texture/Lobby/BoxCrate/T_EffectLightCircle.T_EffectLightCircle" )
		end

		local function placeBadgeImage( tex, sizePx, tint )
			local img = ExImage()
			if tex ~= nil then
				img:SetBrushFromTexture( tex, false )
			end
			img:SetColorAndOpacity( tint )
			img:SetVisibility( ESlateVisibility.HitTestInvisible )
			img:SetRenderTransformPivot( FVector2D( 0.5, 0.5 ) )
			img:SetRenderOpacity( 0.0 )
			local sl = canvas:AddChildToCanvas( img )
			if sl ~= nil then
				local anchors = FAnchors()
				anchors.Minimum = FVector2D( 1.0, 1.0 )
				anchors.Maximum = FVector2D( 1.0, 1.0 )
				sl:SetAnchors( anchors )
				sl:SetAlignment( FVector2D( 0.5, 0.5 ) )
				sl:SetAutoSize( false )
				sl:SetSize( FVector2D( sizePx, sizePx ) )
				sl:SetPosition( FVector2D( -34.0, -32.0 ) )
			end
			return img
		end

		local glowTint = FLinearColor( 1.00, 0.12, 0.20, 1.0 )
		local markTint = FLinearColor( 0.58, 0.60, 0.64, 1.0 )
		local glowImg = placeBadgeImage( glowTex, 62.0, glowTint )
		local markImg = placeBadgeImage( markTex, 42.0, markTint )

		root:AddToViewport( 8500 )
		h.root = root
		h.glowImg = glowImg
		h.markImg = markImg

		if not h.loggedInit then
			h.loggedInit = true
			pcall( ff7fsLog, "[LayaHud] Initialized VR Battle Menu bottom-right Laya indicator (nativeTex=" .. tostring( usedNative ) .. ")" )
		end
	end )
	if not okBuild and ff7fsLog then
		pcall( ff7fsLog, "[LayaHud] ERR: " .. tostring( errBuild ) )
	end
	return ( h.root ~= nil and slua ~= nil and slua.isValid( h.root ) )
end

function M._tickHudIndicator( dt )
	local h = M._hud
	local step = tonumber( dt ) or 0.016
	if step < 0.0 then step = 0.0 elseif step > 0.1 then step = 0.1 end
	h.clock = h.clock + step

	local allowLogo = true
	if Global.UserSettings ~= nil and Global.UserSettings.get ~= nil then
		allowLogo = ( Global.UserSettings.get( "laya", "show_corner_logo", true ) ~= false )
	end
	local isActive = allowLogo and M.isEnabled() and ( h.clock <= ( h.activeUntil or 0.0 ) ) and isVrBattleMenuVisible()
	if isActive then
		h.fade = math.min( 1.0, h.fade + step / 0.25 )
	else
		h.fade = math.max( 0.0, h.fade - step / 0.20 )
	end
	if h.pulse > 0.0 then
		h.pulse = math.max( 0.0, h.pulse - step / 1.25 )
	end

	if h.fade <= 0.002 then
		if h.root ~= nil and slua ~= nil and slua.isValid( h.root ) then
			pcall( h.root.SetVisibility, h.root, ESlateVisibility.Collapsed )
		end
		return
	end

	if not ensureHudWidget() then
		return
	end

	pcall( function()
		h.root:SetVisibility( ESlateVisibility.HitTestInvisible )

		local e = math.min( 1.0, math.max( 0.0, h.pulse ) )
		local k = e * e * ( 3.0 - 2.0 * e )

		local angularSpeed = -42.0 - 115.0 * k
		h.angle = ( h.angle + angularSpeed * step ) % 360.0

		local f = h.fade
		local mr = 0.58 + ( 0.98 - 0.58 ) * k
		local mg = 0.60 + ( 0.14 - 0.60 ) * k
		local mb = 0.64 + ( 0.22 - 0.64 ) * k
		local markScale = 0.96 + 0.14 * k
		local markAlpha = f * ( 0.74 + 0.26 * k )
		local glowScale = 0.85 + 0.38 * k
		local glowAlpha = f * ( 0.78 * k )

		if h.markImg ~= nil and slua.isValid( h.markImg ) then
			h.markImg:SetColorAndOpacity( FLinearColor( mr, mg, mb, 1.0 ) )
			h.markImg:SetRenderTransformAngle( h.angle )
			h.markImg:SetRenderScale( FVector2D( markScale, markScale ) )
			h.markImg:SetRenderOpacity( markAlpha )
		end
		if h.glowImg ~= nil and slua.isValid( h.glowImg ) then
			h.glowImg:SetColorAndOpacity( FLinearColor( 1.00, 0.12, 0.20, 1.0 ) )
			h.glowImg:SetRenderTransformAngle( ( -h.angle * 0.35 ) % 360.0 )
			h.glowImg:SetRenderScale( FVector2D( glowScale, glowScale ) )
			h.glowImg:SetRenderOpacity( glowAlpha )
		end
	end )
end

function M.notifyActivity( holdSec, isBrainPulse )
	if not M.isEnabled() then return end
	local h = M._hud
	if not h.tickRegistered then
		pcall( function()
			if TickFrameManager ~= nil and TickFrameManager.getInstance ~= nil then
				TickFrameManager.getInstance():registerGlobalTickFunc( 250, M._tickHudIndicator )
				h.tickRegistered = true
			end
		end )
	end
	local target = h.clock + ( tonumber( holdSec ) or 1.2 )
	if target > ( h.activeUntil or 0.0 ) then
		h.activeUntil = target
	end
	if isBrainPulse then
		h.pulse = 1.25
	end
end

-----------------------------------------------------
-- Single BattleSystem entry point (no-op when Laya switch is OFF)
-----------------------------------------------------
function M.tickBattle( bs, dt, enableCompanion )
	if not M.isEnabled() then
		return
	end
	M.notifyActivity( 0.85, false )
	-- Optional autonomous evaluation flag (files/laya_auto_battle.txt == "1"): auto-enable BOT ON at match start
	if bs ~= nil and not bs._ff7fsAutoBotChecked then
		bs._ff7fsAutoBotChecked = true
		if M.isAutoBattleFlag() and not M._playerBotEnabled then
			M.setPlayerBotEnabled( true )
		end
	end
	local playerBot = M.isPlayerBotEnabled()
	if playerBot or enableCompanion then
		local okC, errC = pcall( M.updateAiCompanion, bs, dt, playerBot )
		if not okC and ff7fsLog then
			local clk = ( bs ~= nil and bs._ff7fsBotClock ) or 0
			if bs == nil or clk >= ( bs._ff7fsAiErrLogNext or 0 ) then
				if bs ~= nil then bs._ff7fsAiErrLogNext = clk + 5.0 end
				pcall( ff7fsLog, "[LayaPlayerBot] ERR: " .. tostring( errC ) )
				emitTeleEvent( bs, "LUA_ERR", tostring( errC ), { src = "PlayerBot" } )
			end
		end
	else
		M.cleanupAiCompanion( bs )
	end
	local okE, errE = pcall( M.updateEnemyBots, bs, dt )
	if not okE and ff7fsLog then
		local clk = ( bs ~= nil and bs._ff7fsBotClock ) or 0
		if bs == nil or clk >= ( bs._ff7fsBotErrLogNext or 0 ) then
			if bs ~= nil then bs._ff7fsBotErrLogNext = clk + 5.0 end
			pcall( ff7fsLog, "[LayaEnemyBots] ERR: " .. tostring( errE ) )
		end
	end
end

return M
