import OddSumSpec
import Lean.Elab.Tactic.Omega

theorem oddSum_eq_square : OddSumClaim := by
  intro n
  induction n with
  | zero => rfl
  | succ n ih =>
    calc
      oddSum (Nat.succ n) = n * n + (2 * n + 1) := by
        simp only [oddSum, ih]
      _ = Nat.succ n * Nat.succ n := by
        rw [Nat.succ_mul n (Nat.succ n), Nat.mul_succ n n]
        omega
