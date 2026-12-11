def myRev {α : Type} : List α → List α
  | [] => []
  | x :: xs => myRev xs ++ [x]

theorem myRev_length {α : Type} (xs : List α) : (myRev xs).length = xs.length := by
  sorry
