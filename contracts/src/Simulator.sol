// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;
import {FlashArbV2, IERC20} from "./FlashArbV2.sol";
import {Hop} from "./Hops.sol";

/// Used ONLY inside eth_call with a state override (never deployed): it is the
/// "owner" of a FlashArbV2 copy, runs execute() against the REAL Base state at a
/// given block, and returns the profit + gas. Nothing is broadcast.
contract Simulator {
    function sim(address bot, uint8 lender, address token, uint256 amount, Hop[] calldata hops)
        external returns (bool ok, uint256 profit, uint256 gasUsed, bytes memory reason)
    {
        uint256 g = gasleft();
        try FlashArbV2(payable(bot)).execute(lender, token, amount, hops, 0) {
            ok = true; profit = IERC20(token).balanceOf(bot);
        } catch (bytes memory r) { reason = r; }
        gasUsed = g - gasleft();
    }
}
