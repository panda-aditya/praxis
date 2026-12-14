// Python bindings for Fulcrum's order book, matching engine, venue and LOBSTER replay.
//
// Everything stays in Fulcrum's integer units: prices in ticks (LOBSTER's are dollars x
// 10,000), quantities in shares, times in nanoseconds. Results are copied out as plain
// values, and the book, positions and venue a replay owns are returned as views that live
// as long as their owner.

#include "fulcrum/lobster.hpp"
#include "fulcrum/lobster_replay.hpp"
#include "fulcrum/matching_engine.hpp"
#include "fulcrum/order_book.hpp"
#include "fulcrum/position_keeper.hpp"
#include "fulcrum/venue.hpp"

#include <pybind11/native_enum.h>
#include <pybind11/operators.h>
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include <fstream>
#include <optional>
#include <string>
#include <utility>
#include <vector>

namespace py = pybind11;
using namespace fulcrum;

namespace {

py::list self_trades(const std::vector<MatchingEngine::SelfTradeCancel>& cancels) {
    py::list out;
    for (const auto& c : cancels) out.append(py::make_tuple(c.order_id, c.quantity));
    return out;
}

lobster::ReplayReport replay_files(const std::string& messages_path, const std::string& book_path,
                                   const lobster::ReplayConfig& config) {
    std::ifstream messages(messages_path, std::ios::binary);
    std::ifstream book(book_path, std::ios::binary);
    if (!messages) throw std::invalid_argument("cannot open " + messages_path);
    if (!book) throw std::invalid_argument("cannot open " + book_path);
    return lobster::replay(messages, book, config);
}

} // namespace

void bind_lob(py::module_& m) {
    py::native_enum<TimeInForce>(m, "TimeInForce", "enum.IntEnum")
        .value("GTC", TimeInForce::GTC)
        .value("IOC", TimeInForce::IOC)
        .value("FOK", TimeInForce::FOK)
        .finalize();

    py::native_enum<SelfTradePolicy>(m, "SelfTradePolicy", "enum.IntEnum")
        .value("CancelResting", SelfTradePolicy::CancelResting)
        .value("CancelAggressor", SelfTradePolicy::CancelAggressor)
        .finalize();

    py::class_<Trade>(m, "Trade")
        .def_readonly("seq", &Trade::seq)
        .def_readonly("buy_order_id", &Trade::buy_order_id)
        .def_readonly("sell_order_id", &Trade::sell_order_id)
        .def_readonly("buy_account", &Trade::buy_account)
        .def_readonly("sell_account", &Trade::sell_account)
        .def_readonly("aggressor_order_id", &Trade::aggressor_order_id)
        .def_readonly("price", &Trade::price)
        .def_readonly("quantity", &Trade::quantity);

    py::class_<Order>(m, "Order")
        .def_readonly("id", &Order::id)
        .def_readonly("account", &Order::account)
        .def_readonly("side", &Order::side)
        .def_readonly("price", &Order::price)
        .def_readonly("quantity", &Order::quantity)
        .def_readonly("seq", &Order::seq);

    py::class_<OrderBook>(m, "OrderBook")
        .def(py::init<std::string>(), py::arg("symbol"))
        .def("add_order", &OrderBook::add_order, py::arg("id"), py::arg("account"),
             py::arg("side"), py::arg("price"), py::arg("quantity"))
        .def("cancel_order", &OrderBook::cancel_order, py::arg("id"))
        .def("modify_order", &OrderBook::modify_order, py::arg("id"), py::arg("price"),
             py::arg("quantity"))
        .def("reduce_quantity", &OrderBook::reduce_quantity, py::arg("id"), py::arg("quantity"))
        .def_property_readonly("symbol", &OrderBook::symbol)
        .def("best_bid", &OrderBook::best_bid)
        .def("best_ask", &OrderBook::best_ask)
        .def("spread", &OrderBook::spread)
        .def("mid_price", &OrderBook::mid_price)
        .def("depth_at", &OrderBook::depth_at, py::arg("side"), py::arg("price"))
        .def("total_depth", &OrderBook::total_depth, py::arg("side"))
        .def("open_quantity", &OrderBook::open_quantity, py::arg("account"), py::arg("side"))
        .def("order_count", &OrderBook::order_count)
        .def("contains", &OrderBook::contains, py::arg("id"))
        .def("get_order", &OrderBook::get_order, py::arg("id"), py::return_value_policy::copy)
        .def("orders_at", &OrderBook::orders_at, py::arg("side"), py::arg("price"))
        .def("front_at", &OrderBook::front_at, py::arg("side"), py::arg("price"))
        .def("resting_orders", &OrderBook::resting_orders)
        .def("orders_of", &OrderBook::orders_of, py::arg("account"))
        .def("bid_levels", &OrderBook::bid_levels, py::arg("max_levels") = 10)
        .def("ask_levels", &OrderBook::ask_levels, py::arg("max_levels") = 10);

    py::class_<MatchingEngine::NewOrderResult>(m, "MatchResult")
        .def_readonly("trades", &MatchingEngine::NewOrderResult::trades)
        .def_readonly("resting_quantity", &MatchingEngine::NewOrderResult::resting_quantity)
        .def_readonly("rejected", &MatchingEngine::NewOrderResult::rejected)
        .def_property_readonly("self_trade_cancelled",
                               [](const MatchingEngine::NewOrderResult& r) {
                                   return self_trades(r.self_trade_cancelled);
                               })
        .def_readonly("aggressor_cancelled_quantity",
                      &MatchingEngine::NewOrderResult::aggressor_cancelled_quantity);

    py::class_<MatchingEngine>(m, "MatchingEngine")
        .def(py::init<std::string, SelfTradePolicy>(), py::arg("symbol"),
             py::arg("self_trade_policy") = SelfTradePolicy::CancelResting)
        .def(
            "submit",
            [](MatchingEngine& e, OrderId id, AccountId account, Side side, OrderType type,
               Price price, Quantity quantity, TimeInForce tif) {
                return e.submit({id, account, side, type, price, quantity, tif});
            },
            py::kw_only(), py::arg("id"), py::arg("account"), py::arg("side"), py::arg("type"),
            py::arg("price"), py::arg("quantity"), py::arg("time_in_force") = TimeInForce::GTC)
        .def("cancel_order", &MatchingEngine::cancel_order, py::arg("id"))
        .def("reduce_order", &MatchingEngine::reduce_order, py::arg("id"),
             py::arg("new_quantity"))
        .def("replace_order", &MatchingEngine::replace_order, py::arg("id"),
             py::arg("new_price"), py::arg("new_quantity"))
        .def_property_readonly("book", &MatchingEngine::book, py::return_value_policy::reference_internal)
        .def_property_readonly("self_trade_policy", &MatchingEngine::self_trade_policy);

    py::class_<PositionKeeper>(m, "PositionKeeper")
        .def("accounts", &PositionKeeper::accounts)
        .def("position", &PositionKeeper::position, py::arg("account"))
        .def("cost_basis", &PositionKeeper::cost_basis, py::arg("account"))
        .def("realized_pnl", &PositionKeeper::realized_pnl, py::arg("account"))
        .def("unrealized_pnl", &PositionKeeper::unrealized_pnl, py::arg("account"),
             py::arg("mark"))
        .def("total_pnl", &PositionKeeper::total_pnl, py::arg("account"), py::arg("mark"));

    py::class_<VenueConfig>(m, "VenueConfig")
        .def(py::init([](Price max_abs_price, std::optional<Price> reference_seed,
                         SelfTradePolicy policy) {
                 VenueConfig c;
                 c.max_abs_price = max_abs_price;
                 c.reference_seed = reference_seed;
                 c.self_trade_policy = policy;
                 return c;
             }),
             py::kw_only(), py::arg("max_abs_price"), py::arg("reference_seed"),
             py::arg("self_trade_policy") = SelfTradePolicy::CancelResting)
        .def_readonly("max_abs_price", &VenueConfig::max_abs_price)
        .def_readonly("reference_seed", &VenueConfig::reference_seed)
        .def_readonly("self_trade_policy", &VenueConfig::self_trade_policy);

    py::class_<Venue> venue(m, "Venue");

    py::native_enum<Venue::Status>(m, "VenueStatus", "enum.IntEnum")
        .value("Accepted", Venue::Status::Accepted)
        .value("Rejected", Venue::Status::Rejected)
        .value("FokUnfilled", Venue::Status::FokUnfilled)
        .value("NotOwner", Venue::Status::NotOwner)
        .value("UnknownOrder", Venue::Status::UnknownOrder)
        .value("Halted", Venue::Status::Halted)
        .finalize();

    py::class_<Venue::Result>(m, "VenueResult")
        .def_readonly("status", &Venue::Result::status)
        .def_readonly("reject_reason", &Venue::Result::reject_reason)
        .def_readonly("trades", &Venue::Result::trades)
        .def_readonly("resting_quantity", &Venue::Result::resting_quantity)
        .def_property_readonly(
            "self_trade_cancelled",
            [](const Venue::Result& r) { return self_trades(r.self_trade_cancelled); })
        .def_readonly("aggressor_cancelled_quantity", &Venue::Result::aggressor_cancelled_quantity)
        .def_readonly("killed_accounts", &Venue::Result::killed_accounts)
        .def_readonly("kill_cancelled", &Venue::Result::kill_cancelled);

    venue.def(py::init<std::string, VenueConfig>(), py::arg("symbol"), py::arg("config"))
        .def("register_account", &Venue::register_account, py::arg("account"), py::arg("limits"))
        .def(
            "submit",
            [](Venue& v, OrderId id, AccountId account, Side side, OrderType type, Price price,
               Quantity quantity, Timestamp now, TimeInForce tif) {
                return v.submit({id, account, side, type, price, quantity, tif}, now);
            },
            py::kw_only(), py::arg("id"), py::arg("account"), py::arg("side"), py::arg("type"),
            py::arg("price"), py::arg("quantity"), py::arg("now"),
            py::arg("time_in_force") = TimeInForce::GTC)
        .def("cancel", &Venue::cancel, py::arg("id"), py::arg("account"), py::arg("now"))
        .def("reduce", &Venue::reduce, py::arg("id"), py::arg("account"),
             py::arg("new_quantity"), py::arg("now"))
        .def("replace", &Venue::replace, py::arg("id"), py::arg("account"),
             py::arg("new_price"), py::arg("new_quantity"), py::arg("now"))
        .def("engage_kill_switch", &Venue::engage_kill_switch, py::arg("account"))
        .def("disengage_kill_switch", &Venue::disengage_kill_switch, py::arg("account"))
        .def("engage_global_kill_switch", &Venue::engage_global_kill_switch)
        .def("disengage_global_kill_switch", &Venue::disengage_global_kill_switch)
        .def("kill_switch_engaged", &Venue::kill_switch_engaged, py::arg("account"))
        .def("reference_price", &Venue::reference_price)
        .def("last_trade_price", &Venue::last_trade_price)
        .def("is_halted", &Venue::is_halted)
        .def_property_readonly("book", &Venue::book, py::return_value_policy::reference_internal)
        .def_property_readonly("positions", &Venue::positions,
                               py::return_value_policy::reference_internal)
        .def_property_readonly("config", &Venue::config, py::return_value_policy::copy);

    // --- LOBSTER ----------------------------------------------------------------------
    // LOBSTER names are prefixed where they would otherwise be ambiguous at module level.
    auto& lob = m;

    py::register_exception<lobster::ParseError>(lob, "LobsterParseError", PyExc_ValueError);
    py::register_exception<lobster::ReplayError>(lob, "ReplayError", PyExc_ValueError);

    py::native_enum<lobster::EventType>(lob, "EventType", "enum.IntEnum")
        .value("Submit", lobster::EventType::Submit)
        .value("PartialCancel", lobster::EventType::PartialCancel)
        .value("Delete", lobster::EventType::Delete)
        .value("VisibleExecution", lobster::EventType::VisibleExecution)
        .value("HiddenExecution", lobster::EventType::HiddenExecution)
        .value("Cross", lobster::EventType::Cross)
        .value("Halt", lobster::EventType::Halt)
        .finalize();

    py::class_<lobster::Message>(lob, "LobsterMessage")
        .def(py::init([](Timestamp time, lobster::EventType type, OrderId order_id,
                         Quantity size, Price price, Side side) {
                 return lobster::Message{time, type, order_id, size, price, side};
             }),
             py::kw_only(), py::arg("time"), py::arg("type"), py::arg("order_id"),
             py::arg("size"), py::arg("price"), py::arg("side"))
        .def_readonly("time", &lobster::Message::time)
        .def_readonly("type", &lobster::Message::type)
        .def_readonly("order_id", &lobster::Message::order_id)
        .def_readonly("size", &lobster::Message::size)
        .def_readonly("price", &lobster::Message::price)
        .def_readonly("side", &lobster::Message::side)
        .def(py::self == py::self);

    py::class_<lobster::BookRow>(lob, "BookRow")
        .def_property_readonly("asks",
                               [](const lobster::BookRow& r) {
                                   py::list out;
                                   for (const auto& l : r.asks) out.append(py::make_tuple(l.price, l.size));
                                   return out;
                               })
        .def_property_readonly("bids", [](const lobster::BookRow& r) {
            py::list out;
            for (const auto& l : r.bids) out.append(py::make_tuple(l.price, l.size));
            return out;
        });

    lob.def("parse_lobster_time", &lobster::parse_time, py::arg("text"));
    lob.def("parse_lobster_message", &lobster::parse_message, py::arg("text"), py::arg("line"));
    lob.def("parse_lobster_row", &lobster::parse_book_row, py::arg("text"), py::arg("levels"),
            py::arg("line"));
    lob.def("count_lobster_levels", &lobster::count_levels, py::arg("text"), py::arg("line"));

    py::class_<lobster::ReplayConfig>(lob, "ReplayConfig")
        .def(py::init([](Price max_abs_price, bool repair, bool complete) {
                 lobster::ReplayConfig c;
                 c.max_abs_price = max_abs_price;
                 c.repair = repair;
                 c.complete = complete;
                 return c;
             }),
             py::kw_only(), py::arg("max_abs_price") = lobster::ReplayConfig{}.max_abs_price,
             py::arg("repair") = false, py::arg("complete") = false)
        .def_readonly("max_abs_price", &lobster::ReplayConfig::max_abs_price)
        .def_readonly("repair", &lobster::ReplayConfig::repair)
        .def_readonly("complete", &lobster::ReplayConfig::complete);

    using S = lobster::ReplayStats;
    py::class_<S>(lob, "ReplayStats")
        .def_readonly("messages", &S::messages)
        .def_property_readonly("by_type",
                               [](const S& s) {
                                   py::dict out;
                                   for (int t = 1; t <= 7; ++t)
                                       out[py::cast(static_cast<lobster::EventType>(t))] = s.by_type[t];
                                   return out;
                               })
        .def_readonly("rows_scored", &S::rows_scored)
        .def_readonly("rows_agreed", &S::rows_agreed)
        .def_readonly("rows_top_agreed", &S::rows_top_agreed)
        .def_readonly("rows_agreed_after_resync", &S::rows_agreed_after_resync)
        .def_readonly("rows_agreed_before_divergence", &S::rows_agreed_before_divergence)
        .def_readonly("first_divergent_line", &S::first_divergent_line)
        .def_readonly("first_wrong_fill_line", &S::first_wrong_fill_line)
        .def_readonly("first_problem_line", &S::first_problem_line)
        .def_readonly("executions_agreed", &S::executions_agreed)
        .def_readonly("executions_wrong", &S::executions_wrong)
        .def_readonly("executions_unverifiable", &S::executions_unverifiable)
        .def_readonly("executions_after_resync", &S::executions_after_resync)
        .def_readonly("executions_unobservable", &S::executions_unobservable)
        .def_readonly("executions_contradicted", &S::executions_contradicted)
        .def_readonly("executions_stale", &S::executions_stale)
        .def_readonly("executions_rejected", &S::executions_rejected)
        .def_readonly("executions_in_first_message", &S::executions_in_first_message)
        .def_readonly("outside_known_depth", &S::outside_known_depth)
        .def_readonly("contradicted", &S::contradicted)
        .def_readonly("stale", &S::stale)
        .def_readonly("inconsistent", &S::inconsistent)
        .def_readonly("crossing_submits_skipped", &S::crossing_submits_skipped)
        .def_readonly("submits_requeued", &S::submits_requeued)
        .def_readonly("feed_size_corrected", &S::feed_size_corrected)
        .def_readonly("venue_rejects", &S::venue_rejects)
        .def_readonly("levels_resynced", &S::levels_resynced)
        .def_readonly("resync_added", &S::resync_added)
        .def_readonly("resync_trimmed", &S::resync_trimmed)
        .def_readonly("orders_trimmed", &S::orders_trimmed)
        .def_readonly("resync_swapped", &S::resync_swapped)
        .def_readonly("resync_restored", &S::resync_restored)
        .def_readonly("resync_would_cross", &S::resync_would_cross)
        .def_readonly("rows_repaired", &S::rows_repaired)
        .def_readonly("levels_repaired", &S::levels_repaired)
        .def_readonly("repair_added", &S::repair_added)
        .def_readonly("repair_trimmed", &S::repair_trimmed)
        .def_readonly("hidden_volume", &S::hidden_volume)
        .def_readonly("cross_volume", &S::cross_volume)
        .def_readonly("halts", &S::halts);

    lob.def("replay_fully_agreed", &lobster::fully_agreed, py::arg("stats"));

    py::class_<lobster::Replayer>(lob, "Replayer")
        .def(py::init<lobster::ReplayConfig>(), py::arg("config") = lobster::ReplayConfig{})
        .def_property_readonly_static("PASSIVE", [](py::object) { return lobster::Replayer::kPassive; })
        .def_property_readonly_static("AGGRESSOR",
                                      [](py::object) { return lobster::Replayer::kAggressor; })
        .def("initialise", &lobster::Replayer::initialise, py::arg("first"), py::arg("row"),
             py::arg("levels"), py::arg("line"))
        .def("apply", &lobster::Replayer::apply, py::arg("message"), py::arg("row"),
             py::arg("line"))
        .def("finish", &lobster::Replayer::finish)
        .def_property_readonly("stats", &lobster::Replayer::stats, py::return_value_policy::copy)
        .def_property_readonly("venue", &lobster::Replayer::venue,
                               py::return_value_policy::reference_internal);

    py::class_<lobster::ReplayReport>(lob, "ReplayReport")
        .def_readonly("stats", &lobster::ReplayReport::stats)
        .def_readonly("hash", &lobster::ReplayReport::hash)
        .def_readonly("levels", &lobster::ReplayReport::levels);

    lob.def("replay_lobster_files", &replay_files, py::arg("messages"), py::arg("orderbook"),
            py::arg("config") = lobster::ReplayConfig{},
            "Fulcrum's own replay of a message file and its orderbook file, read in C++.");
}
