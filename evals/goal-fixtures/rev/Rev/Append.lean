def myRev {α : Type} : List α → List α
  | [] => []
  | x :: xs => myRev xs ++ [x]

theorem myRev_append {α : Type} (xs ys : List α) : myRev (xs ++ ys) = myRev ys ++ myRev xs := by
  sorry
