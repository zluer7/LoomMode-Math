/-- The empty sum is zero. Step n adds the odd integer at zero-based index n. -/
def oddSum : Nat → Nat
  | 0 => 0
  | n + 1 => oddSum n + (2 * n + 1)

def OddSumClaim : Prop := ∀ n : Nat, oddSum n = n * n
