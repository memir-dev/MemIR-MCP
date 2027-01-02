local BuffService = require(game.ServerScriptService:WaitForChild("BuffService"))
local ok, Fallback = pcall(require, script.Parent.BuffService)

local SkillRunner = {}

function SkillRunner:CastSkill(unit)
    return BuffService:SetModifier(unit, true)
end

return SkillRunner
