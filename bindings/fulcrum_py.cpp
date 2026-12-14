// Python bindings for Fulcrum.
//
// This file binds the pre-trade risk engine: the engine, its limits, the order and
// snapshot it checks, the reject reasons and the market-order protection price. Prices are
// Fulcrum ticks and quantities whole units; praxis/risk.py is the only caller and owns the
// conversion from dollars and shares. The order book, matching engine, venue and LOBSTER
// replay are bound in lob_py.cpp, for research only: no live order goes through them.

#include "fulcrum/risk_engine.hpp"
#include "fulcrum/types.hpp"

#include <pybind11/native_enum.h>
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include <optional>
#include <string>

namespace py = pybind11;
using fulcrum::RejectReason;
using fulcrum::RiskEngine;
using fulcrum::RiskLimits;

void bind_lob(py::module_& m); // lob_py.cpp

namespace {

std::string repr_limits(const RiskLimits& l) {
    return "RiskLimits(max_order_quantity=" + std::to_string(l.max_order_quantity) +
           ", max_order_notional=" + std::to_string(l.max_order_notional) +
           ", max_long=" + std::to_string(l.max_long) +
           ", max_short=" + std::to_string(l.max_short) +
           ", price_band_ticks=" + std::to_string(l.price_band_ticks) +
           ", max_orders_per_window=" + std::to_string(l.max_orders_per_window) +
           ", rate_window=" + std::to_string(l.rate_window) +
           ", max_loss=" + std::to_string(l.max_loss) + ")";
}

} // namespace

PYBIND11_MODULE(_fulcrum, m) {
    m.doc() = "Fulcrum's pre-trade risk engine, order book, matching engine and LOBSTER replay.";
    m.attr("FULCRUM_COMMIT") = FULCRUM_COMMIT;

    py::native_enum<fulcrum::Side>(m, "Side", "enum.IntEnum")
        .value("Buy", fulcrum::Side::Buy)
        .value("Sell", fulcrum::Side::Sell)
        .finalize();

    py::native_enum<fulcrum::OrderType>(m, "OrderType", "enum.IntEnum")
        .value("Limit", fulcrum::OrderType::Limit)
        .value("Market", fulcrum::OrderType::Market)
        .finalize();

    // Values follow the order the checks run in.
    py::native_enum<RejectReason>(m, "RejectReason", "enum.IntEnum")
        .value("PriceOutOfRange", RejectReason::PriceOutOfRange)
        .value("UnknownAccount", RejectReason::UnknownAccount)
        .value("KillSwitch", RejectReason::KillSwitch)
        .value("RateLimited", RejectReason::RateLimited)
        .value("OrderQuantity", RejectReason::OrderQuantity)
        .value("NoReferencePrice", RejectReason::NoReferencePrice)
        .value("PriceBand", RejectReason::PriceBand)
        .value("OrderNotional", RejectReason::OrderNotional)
        .value("PositionLimit", RejectReason::PositionLimit)
        .finalize();

    m.def("reject_reason_name", [](RejectReason r) { return std::string(fulcrum::to_string(r)); },
          py::arg("reason"), "Fulcrum's own name for a reject reason.");

    py::class_<RiskLimits>(m, "RiskLimits")
        .def(py::init([](fulcrum::Quantity max_order_quantity, std::int64_t max_order_notional,
                         std::int64_t max_long, std::int64_t max_short,
                         fulcrum::Price price_band_ticks, std::uint32_t max_orders_per_window,
                         fulcrum::Timestamp rate_window, std::int64_t max_loss) {
                 return RiskLimits{max_order_quantity, max_order_notional, max_long, max_short,
                                   price_band_ticks, max_orders_per_window, rate_window,
                                   max_loss};
             }),
             py::kw_only(), py::arg("max_order_quantity"), py::arg("max_order_notional"),
             py::arg("max_long"), py::arg("max_short"), py::arg("price_band_ticks"),
             py::arg("max_orders_per_window"), py::arg("rate_window"), py::arg("max_loss"))
        .def_readonly("max_order_quantity", &RiskLimits::max_order_quantity)
        .def_readonly("max_order_notional", &RiskLimits::max_order_notional)
        .def_readonly("max_long", &RiskLimits::max_long)
        .def_readonly("max_short", &RiskLimits::max_short)
        .def_readonly("price_band_ticks", &RiskLimits::price_band_ticks)
        .def_readonly("max_orders_per_window", &RiskLimits::max_orders_per_window)
        .def_readonly("rate_window", &RiskLimits::rate_window)
        .def_readonly("max_loss", &RiskLimits::max_loss)
        .def("__repr__", &repr_limits);

    py::class_<RiskEngine> engine(m, "RiskEngine");

    py::class_<RiskEngine::Order>(engine, "Order")
        .def(py::init([](fulcrum::AccountId account, fulcrum::Side side, fulcrum::OrderType type,
                         fulcrum::Price price, fulcrum::Quantity quantity) {
                 return RiskEngine::Order{account, side, type, price, quantity};
             }),
             py::kw_only(), py::arg("account"), py::arg("side"), py::arg("type"),
             py::arg("price"), py::arg("quantity"))
        .def_readonly("account", &RiskEngine::Order::account)
        .def_readonly("side", &RiskEngine::Order::side)
        .def_readonly("type", &RiskEngine::Order::type)
        .def_readonly("price", &RiskEngine::Order::price)
        .def_readonly("quantity", &RiskEngine::Order::quantity);

    py::class_<RiskEngine::Snapshot>(engine, "Snapshot")
        .def(py::init([](std::int64_t position, fulcrum::Quantity open_buy,
                         fulcrum::Quantity open_sell, std::optional<fulcrum::Price> reference,
                         std::optional<fulcrum::Price> best_bid,
                         std::optional<fulcrum::Price> best_ask) {
                 return RiskEngine::Snapshot{position, open_buy, open_sell, reference, best_bid,
                                             best_ask};
             }),
             py::kw_only(), py::arg("position"), py::arg("open_buy"), py::arg("open_sell"),
             py::arg("reference"), py::arg("best_bid") = py::none(),
             py::arg("best_ask") = py::none())
        .def_readonly("position", &RiskEngine::Snapshot::position)
        .def_readonly("open_buy", &RiskEngine::Snapshot::open_buy)
        .def_readonly("open_sell", &RiskEngine::Snapshot::open_sell)
        .def_readonly("reference", &RiskEngine::Snapshot::reference)
        .def_readonly("best_bid", &RiskEngine::Snapshot::best_bid)
        .def_readonly("best_ask", &RiskEngine::Snapshot::best_ask);

    engine.def(py::init<>())
        .def("register_account", &RiskEngine::register_account, py::arg("account"),
             py::arg("limits"))
        .def("is_registered", &RiskEngine::is_registered, py::arg("account"))
        .def("limits", &RiskEngine::limits, py::arg("account"),
             py::return_value_policy::copy)
        .def("check", &RiskEngine::check, py::arg("order"), py::arg("now"),
             py::arg("snapshot"))
        .def("market_protection_price", &RiskEngine::market_protection_price,
             py::arg("account"), py::arg("side"), py::arg("reference"))
        .def("engage_kill_switch", &RiskEngine::engage_kill_switch, py::arg("account"))
        .def("disengage_kill_switch", &RiskEngine::disengage_kill_switch, py::arg("account"))
        .def("engage_global_kill_switch", &RiskEngine::engage_global_kill_switch)
        .def("disengage_global_kill_switch", &RiskEngine::disengage_global_kill_switch)
        .def("kill_switch_engaged", &RiskEngine::kill_switch_engaged, py::arg("account"))
        .def("global_kill_switch_engaged", &RiskEngine::global_kill_switch_engaged);

    bind_lob(m);
}
