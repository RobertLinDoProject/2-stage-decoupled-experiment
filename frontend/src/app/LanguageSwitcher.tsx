import LanguageIcon from "@mui/icons-material/Language";
import { Box, Container, ToggleButton, ToggleButtonGroup, Tooltip } from "@mui/material";
import type { MouseEvent } from "react";
import { setLanguage, useLanguage, type Language } from "../i18n";

export default function LanguageSwitcher() {
  const language = useLanguage();

  const handleChange = (_event: MouseEvent<HTMLElement>, next: Language | null) => {
    if (next) setLanguage(next);
  };

  return (
    <Box component="header" className="language-bar">
      <Container maxWidth="xl" className="language-bar-inner">
        <Tooltip title={language === "en" ? "Display language" : "顯示語言"}>
          <ToggleButtonGroup
            size="small"
            exclusive
            value={language}
            onChange={handleChange}
            aria-label="Display language"
          >
            <ToggleButton value="zh-TW" aria-label="繁體中文"><LanguageIcon fontSize="small" />繁中</ToggleButton>
            <ToggleButton value="en" aria-label="English">EN</ToggleButton>
          </ToggleButtonGroup>
        </Tooltip>
      </Container>
    </Box>
  );
}
