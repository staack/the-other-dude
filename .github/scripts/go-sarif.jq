# Both Go scanners run inside the module. Rebase source locations, including
# code flows and artifact tables, without changing rule documentation links.
def rebase:
  if (.uri? | type) == "string" and (.uri | test("^(/|[a-zA-Z][a-zA-Z0-9+.-]*:)") | not)
  then .uri |= ($moddir + "/" + ltrimstr("./"))
  else . end;

.runs[] |= (
  walk(if type == "object" and has("artifactLocation") then .artifactLocation |= rebase else . end)
  | if has("artifacts") then .artifacts[] |= (if has("location") then .location |= rebase else . end) else . end
)
