import OddSum

-- The expected type is stated independently from the candidate's theorem type.
example : ∀ n : Nat, oddSum n = n * n := oddSum_eq_square

-- Check both the frozen recurrence's endpoint convention and the root proof.
example : oddSum 0 = 0 := rfl
example (n : Nat) : oddSum (n + 1) = oddSum n + (2 * n + 1) := rfl

#print axioms oddSum_eq_square
