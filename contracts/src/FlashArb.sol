// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/*
    FlashArb — a minimal, educational flash-loan arbitrage contract.

    In plain words:
      1. The owner calls `execute(...)`.
      2. We ask Aave V3 to lend us `amount` of a token (no collateral) for the
         duration of this ONE transaction.
      3. Aave immediately calls us back in `executeOperation`. Inside it we:
           - swap the borrowed token -> other token on DEX A (where it's cheap)
           - swap the other token -> borrowed token on DEX B (where it's dear)
      4. We must hand back `amount + premium` (premium = Aave fee, 0.05%).
         If after the swaps we don't have at least that PLUS `minProfit`,
         we revert. A revert undoes the WHOLE transaction as if nothing
         happened — the only cost is the gas for the failed attempt.
      5. Profit stays in this contract; only the owner can withdraw it.

    Written from scratch for this project. Only uses the public interfaces of
    Aave V3, Uniswap V3 SwapRouter02 and Uniswap V2-style routers.
*/

interface IERC20 {
    function balanceOf(address) external view returns (uint256);
    function approve(address, uint256) external returns (bool);
    function transfer(address, uint256) external returns (bool);
}

/// Aave V3 Pool (only what we use)
interface IAavePool {
    function flashLoanSimple(address receiver, address asset, uint256 amount, bytes calldata params, uint16 referral) external;
}

/// Uniswap V3 SwapRouter02 (no deadline field). Also fits forks with the same ABI.
interface IV3Router {
    struct ExactInputSingleParams {
        address tokenIn;
        address tokenOut;
        uint24 fee;
        address recipient;
        uint256 amountIn;
        uint256 amountOutMinimum;
        uint160 sqrtPriceLimitX96;
    }
    function exactInputSingle(ExactInputSingleParams calldata) external payable returns (uint256);
}

/// Uniswap V2 / SushiSwap V2 router
interface IV2Router {
    function swapExactTokensForTokens(uint256 amountIn, uint256 amountOutMin, address[] calldata path, address to, uint256 deadline)
        external returns (uint256[] memory);
}

contract FlashArb {
    enum DexKind { V3_ROUTER02, V2_ROUTER }

    /// One swap leg: which router, what kind, which fee tier (V3 only)
    struct Leg {
        DexKind kind;
        address router;
        uint24 fee; // e.g. 500 = 0.05%; ignored for V2
    }

    address public immutable owner;
    IAavePool public immutable aave;

    event ArbExecuted(address indexed asset, uint256 borrowed, uint256 premium, uint256 profit);

    error NotOwner();
    error NotAave();
    error BadInitiator();
    error NotProfitable(uint256 balanceAfter, uint256 required);

    modifier onlyOwner() {
        if (msg.sender != owner) revert NotOwner();
        _;
    }

    constructor(address aavePool) {
        owner = msg.sender;
        aave = IAavePool(aavePool);
    }

    /// @notice Owner-only entry point. Borrows `amount` of `asset`, runs asset->mid on legA,
    ///         mid->asset on legB, repays, and keeps at least `minProfit` or reverts.
    function execute(address asset, address mid, uint256 amount, Leg calldata legA, Leg calldata legB, uint256 minProfit)
        external
        onlyOwner
    {
        bytes memory params = abi.encode(mid, legA, legB, minProfit);
        aave.flashLoanSimple(address(this), asset, amount, params, 0);
    }

    /// @notice Aave calls this right after sending us the loan.
    function executeOperation(address asset, uint256 amount, uint256 premium, address initiator, bytes calldata params)
        external
        returns (bool)
    {
        // Only Aave may call this, and only for loans WE started (stops strangers abusing it).
        if (msg.sender != address(aave)) revert NotAave();
        if (initiator != address(this)) revert BadInitiator();

        (address mid, Leg memory legA, Leg memory legB, uint256 minProfit) =
            abi.decode(params, (address, Leg, Leg, uint256));

        uint256 startBal = IERC20(asset).balanceOf(address(this)) - amount; // profit kept from earlier runs

        // Leg A: borrowed token -> mid token
        uint256 midOut = _swap(legA, asset, mid, amount);
        // Leg B: mid token -> borrowed token
        _swap(legB, mid, asset, midOut);

        uint256 balAfter = IERC20(asset).balanceOf(address(this));
        uint256 required = startBal + amount + premium + minProfit;
        if (balAfter < required) revert NotProfitable(balAfter, required); // undo everything

        // Let Aave pull back the loan + fee
        _approve(asset, address(aave), amount + premium);
        emit ArbExecuted(asset, amount, premium, balAfter - startBal - amount - premium);
        return true;
    }

    function _swap(Leg memory leg, address tokenIn, address tokenOut, uint256 amountIn) internal returns (uint256 out) {
        _approve(tokenIn, leg.router, amountIn);
        if (leg.kind == DexKind.V3_ROUTER02) {
            out = IV3Router(leg.router).exactInputSingle(
                IV3Router.ExactInputSingleParams({
                    tokenIn: tokenIn,
                    tokenOut: tokenOut,
                    fee: leg.fee,
                    recipient: address(this),
                    amountIn: amountIn,
                    amountOutMinimum: 0, // the final profit check protects us instead
                    sqrtPriceLimitX96: 0
                })
            );
        } else {
            address[] memory path = new address[](2);
            path[0] = tokenIn;
            path[1] = tokenOut;
            uint256[] memory amts =
                IV2Router(leg.router).swapExactTokensForTokens(amountIn, 0, path, address(this), block.timestamp);
            out = amts[1];
        }
    }

    /// Approve that also works with tokens like USDT that need a reset to 0 first.
    function _approve(address token, address spender, uint256 amt) internal {
        (bool ok,) = token.call(abi.encodeWithSelector(IERC20.approve.selector, spender, 0));
        (bool ok2, bytes memory r) = token.call(abi.encodeWithSelector(IERC20.approve.selector, spender, amt));
        require(ok && ok2 && (r.length == 0 || abi.decode(r, (bool))), "approve failed");
    }

    /// @notice Owner pulls profits (or any stuck token) out.
    function withdraw(address token, address to) external onlyOwner {
        uint256 bal = IERC20(token).balanceOf(address(this));
        (bool ok, bytes memory r) = token.call(abi.encodeWithSelector(IERC20.transfer.selector, to, bal));
        require(ok && (r.length == 0 || abi.decode(r, (bool))), "transfer failed");
    }
}
