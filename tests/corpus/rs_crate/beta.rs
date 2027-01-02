use crate::alpha::alpha_step;

pub struct BetaState;

pub fn beta_step(x: i32) -> i32 {
    if x > 0 { alpha_step(x - 1) } else { 0 }
}
