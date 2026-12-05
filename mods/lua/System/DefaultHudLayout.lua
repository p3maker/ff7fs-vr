-----------------------------------------------------
--
-- DefaultHudLayout
-- [FF7FS local preservation] Clean PC & VR default Battle HUD layout:
-- places all mobile touchscreen combat/movement controls neatly inside
-- the native top hidden-buttons tray (OperationSetting otherRegion) so
-- gameplay stays clutter-free on Keyboard+Mouse and Meta Quest 3 VR,
-- while remaining 100% customizable in Options -> Customize Layout.
--
-----------------------------------------------------
Global.DefaultHudLayout = Global.DefaultHudLayout or {}
local M = Global.DefaultHudLayout

-- Ordered left-to-right across the native top hidden area (Y < 0 in battle,
-- revealed inside the blue hidden tray when opening otherRegion in Customize).
local HIDDEN_TOUCH_PARTS = {
	{ view = "BattleActionView",          key = "directionSlot",             x =   56, y = -196 },
	{ view = "BattleInventoryActionView", key = "materiaCancelButtonPanel",  x =  136, y = -194 },
	{ view = "BattleActionView",          key = "attackIconSlot_1",          x =   56, y = -102,
	  deps = { "attacklGamePadNormalCanvasPanel_1" } },
	{ view = "BattleTouchView",           key = "joystickPlayerTouchWidget", x =  210, y = -126 },
	{ view = "BattleSummonActionView",    key = "moveUpButtonPanel",         x =  360, y = -118 },
	{ view = "BattleSummonActionView",    key = "moveDownButtonPanel",       x =  462, y = -118 },
	{ view = "BattleActionView",          key = "meleeAttackButton",         x =  568, y = -118,
	  deps = { "meleeAttaclNormalCanvasPanel" } },
	{ view = "BattleActionView",          key = "attackIconSlot_2",          x =  680, y = -118,
	  deps = { "attacklGamePadNormalCanvasPanel_2" } },
	{ view = "BattleActionView",          key = "reloadCanvasPanel",         x =  782, y = -118 },
	{ view = "BattleActionView",          key = "doorCanvasPanel",           x =  882, y = -118 },
	{ view = "BattleActionView",          key = "crouchButton",              x = 1028, y = -118,
	  deps = { "crouchOrProneOrdodgeGamePadNormalCanvasPanel" } },
	{ view = "BattleActionView",          key = "sprintButton",              x = 1122, y = -118 },
	{ view = "BattleActionView",          key = "jumpButton",                x = 1122, y = -200,
	  deps = { "jumpGamePadNormalCanvasPanel" } },
	{ view = "BattleActionView",          key = "aimModeTouchPanel",         x = 1216, y = -118 },
}

local DESIGN_MAX_X = 1280.0

function M.isEmptyLayout( partsData )
	if type( partsData ) ~= "table" then return true end
	for viewName, viewData in pairs( partsData ) do
		if viewName ~= "categoryVersion" and type( viewData ) == "table" then
			for _ in pairs( viewData ) do
				return false
			end
		end
	end
	return true
end

function M.deepCopyPartsData( src )
	local dst = {}
	if type( src ) ~= "table" then return dst end
	for viewName, viewData in pairs( src ) do
		if type( viewData ) == "table" then
			dst[ viewName ] = {}
			for widgetName, entry in pairs( viewData ) do
				if type( entry ) == "table" then
					local copy = {}
					if type( entry.pos ) == "table" then
						copy.pos = { X = entry.pos.X, Y = entry.pos.Y }
					end
					if entry.scale ~= nil then copy.scale = entry.scale end
					if entry.opacity ~= nil then copy.opacity = entry.opacity end
					dst[ viewName ][ widgetName ] = copy
				end
			end
		end
	end
	return dst
end

local function computeSlotPosForScreenCenter( umg, targetX, targetY, vpW, vpH )
	if umg == nil or umg.Slot == nil then return nil, nil end
	local ok, posX, posY, origX, origY = pcall( function()
		local slot = umg.Slot
		local anc = slot:GetAnchors()
		local al = slot:GetAlignment()
		local sz = slot:GetSize()
		local orig = slot:GetPosition()

		local ax = ( anc ~= nil and anc.Minimum ~= nil and anc.Minimum.X ) or 0.0
		local ay = ( anc ~= nil and anc.Minimum ~= nil and anc.Minimum.Y ) or 0.0
		local alX = ( al ~= nil and al.X ) or 0.0
		local alY = ( al ~= nil and al.Y ) or 0.0
		local w = ( sz ~= nil and sz.X ) or 0.0
		local h = ( sz ~= nil and sz.Y ) or 0.0

		-- Guarantee bottom edge stays strictly above Y = 0 in battle (completely hidden)
		local halfH = ( h > 0.0 ) and ( h * 0.5 ) or 48.0
		local safeY = targetY
		if ( safeY + halfH ) > -12.0 then
			safeY = -( halfH + 12.0 )
		end

		local nx = targetX - ( ax * vpW ) - ( ( 0.5 - alX ) * w )
		local ny = safeY - ( ay * vpH ) - ( ( 0.5 - alY ) * h )
		return nx, ny, orig.X, orig.Y
	end )
	if not ok or posX == nil or posY == nil then return nil, nil end
	return { X = posX, Y = posY }, { X = posX - origX, Y = posY - origY }
end

function M.buildPartsData( getViewFn )
	local partsData = {}
	if type( getViewFn ) ~= "function" then return partsData end

	local vpW, vpH = 1600.0, 720.0
	pcall( function()
		if CommonUtility ~= nil and CommonUtility.getScaledViewportSize ~= nil then
			local vp = CommonUtility.getScaledViewportSize()
			if vp ~= nil and vp.X ~= nil and vp.X > 100.0 and vp.Y ~= nil and vp.Y > 100.0 then
				vpW, vpH = vp.X, vp.Y
			end
		end
	end )

	-- Scale X positions smoothly on narrower viewports (e.g., 16:9 or VR) so every button stays inside the top hidden tray
	local scaleX = 1.0
	if vpW < DESIGN_MAX_X then
		scaleX = math.max( 0.65, ( vpW - 40.0 ) / DESIGN_MAX_X )
	end

	for _, item in ipairs( HIDDEN_TOUCH_PARTS ) do
		local okV, view = pcall( getViewFn, item.view )
		if okV and view ~= nil and view.getUIRef ~= nil then
			local okU, umg = pcall( view.getUIRef, view, item.key )
			if okU and umg ~= nil then
				local targetX = item.x * scaleX
				local newPos, delta = computeSlotPosForScreenCenter( umg, targetX, item.y, vpW, vpH )
				if newPos ~= nil then
					partsData[ item.view ] = partsData[ item.view ] or {}
					partsData[ item.view ][ item.key ] = { pos = newPos }

					if item.deps ~= nil and delta ~= nil then
						for _, depKey in ipairs( item.deps ) do
							local okD, depUmg = pcall( view.getUIRef, view, depKey )
							if okD and depUmg ~= nil and depUmg.Slot ~= nil then
								local okP, depOrig = pcall( depUmg.Slot.GetPosition, depUmg.Slot )
								if okP and depOrig ~= nil then
									partsData[ item.view ][ depKey ] = {
										pos = { X = depOrig.X + delta.X, Y = depOrig.Y + delta.Y },
									}
								end
							end
						end
					end
				end
			end
		end
	end

	return partsData
end

return M
