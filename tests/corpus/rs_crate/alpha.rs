use crate::beta::{beta_step, BetaState as BS};

pub fn alpha_step(x: i32) -> i32 {
    let _ = BS;
    beta_step(x + 1)
}
