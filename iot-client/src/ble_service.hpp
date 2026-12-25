#pragma once

#include <string>

class AppController;

bool bleServiceStart(AppController* app);
void bleServiceNotifyTelemetry(const std::string& jsonPayload);
bool bleServiceIsConnected();
