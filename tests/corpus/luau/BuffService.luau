local BuffService = {}

--[=[
function FakeCommentFunction(a, b)
    return a + b
end
]=]

function BuffService:SetModifier<T>(unit: T, flag: boolean): (boolean, string)
    local tag = `Unit ({if flag then "Boosted" else "Normal"})`
    local scale =
        if flag then 2.0
        elseif unit then 1.5
        else 1.0
    local extra =
        if scale > 1.0 then 5
        else 0
    return true, tag
end

local function helperAfterMultilineIf(x: number): number
    return x + 1
end

return BuffService
