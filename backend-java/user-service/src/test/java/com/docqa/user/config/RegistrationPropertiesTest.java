package com.docqa.user.config;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import org.junit.jupiter.api.Test;

class RegistrationPropertiesTest {

    @Test
    void blankOrMissingModeFallsBackToLegacySwitch() {
        RegistrationProperties properties = new RegistrationProperties();
        AuthProperties auth = new AuthProperties();

        auth.setSelfRegistrationEnabled(false);
        assertThat(properties.isExplicit()).isFalse();
        assertThat(properties.effectiveMode(auth)).isEqualTo(RegistrationMode.CLOSED);

        auth.setSelfRegistrationEnabled(true);
        assertThat(properties.effectiveMode(auth)).isEqualTo(RegistrationMode.OPEN);

        properties.setMode("  ");
        assertThat(properties.isExplicit()).isFalse();
        assertThat(properties.effectiveMode(auth)).isEqualTo(RegistrationMode.OPEN);
    }

    @Test
    void explicitModeOverridesLegacySwitchAndIsCaseInsensitive() {
        RegistrationProperties properties = new RegistrationProperties();
        AuthProperties auth = new AuthProperties();
        auth.setSelfRegistrationEnabled(true);

        properties.setMode("  INVITE ");
        assertThat(properties.isExplicit()).isTrue();
        assertThat(properties.effectiveMode(auth)).isEqualTo(RegistrationMode.INVITE);

        properties.setMode("closed");
        assertThat(properties.effectiveMode(auth)).isEqualTo(RegistrationMode.CLOSED);
        assertThat(RegistrationMode.INVITE.wireValue()).isEqualTo("invite");
        assertThat(RegistrationMode.fromWire("OPEN")).isEqualTo(RegistrationMode.OPEN);
    }

    @Test
    void invalidModeFailsFast() {
        RegistrationProperties properties = new RegistrationProperties();

        assertThatThrownBy(() -> properties.setMode("public"))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessageContaining("closed, invite, open");
    }
}